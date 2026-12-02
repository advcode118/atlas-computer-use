"""Offline integration tests for deterministic Compass diagnostics and bounded recovery."""

import json

import pytest

from atlas import llm, providers, store
from atlas.contract import ExecutionReceipt, infer_output_type
from atlas.compass import CompassEngine, Diagnostic, GoalSpec, triage
from atlas.compass import actions_api


def receipt(spec, output=None, *, status="ok", verified=True, errors=None, evidence=None,
            effect_class=None, actions=None):
    value = output if status == "ok" else None
    return ExecutionReceipt(
        task_id=spec.id,
        site=spec.site or "",
        task_kind=spec.task_kind,
        effect_class=effect_class or spec.effect_class,
        status=status,
        verified=verified,
        output=value,
        output_type=infer_output_type(value),
        final_url=spec.start_url,
        final_text=str(output) if output is not None else "",
        session_id=spec.session_id,
        script_actions=list(actions or []),
        evidence=dict(evidence or {}),
        errors=list(errors if errors is not None else ([] if status == "ok" else ["leaf failed"])),
    )


def planner(responses):
    state = {"i": 0, "calls": 0, "prompts": []}

    def complete(model, system, prompt, json_schema=None, timeout_s=180):
        state["calls"] += 1
        state["prompts"].append(prompt)
        response = responses[min(state["i"], len(responses) - 1)]
        state["i"] += 1
        return {"json": response, "text": "", "usd": 0.0, "latency_s": 0.0, "attempts": 1}

    complete.state = state
    return complete


def leaf(action_id="read", task="read the price", slug="item"):
    return {
        "type": "run_step",
        "id": action_id,
        "task": task,
        "site": "one.test",
        "start_url": f"http://one.test/{slug}",
    }


def finish(result, sources, action_id="done", depends_on=None):
    return {
        "type": "finish",
        "id": action_id,
        "result": result,
        "sources": list(sources),
        "depends_on": list(depends_on if depends_on is not None else sources),
    }


def compute(action_id, expression, inputs, depends_on):
    return {
        "type": "compute",
        "id": action_id,
        "expression": expression,
        "inputs": inputs,
        "depends_on": list(depends_on),
    }


def grounded_repair_plan(leaf_id="read", finish_id="done"):
    return {"actions": [
        compute("calc", "x", {"x": f"@{leaf_id}.output.price"}, [leaf_id]),
        finish({"answer": "@calc.output"}, [leaf_id, "calc"], action_id=finish_id, depends_on=["calc"]),
    ]}


def seed_shape(tmp_path, host="one.test", item="chair"):
    version = store.save(host, {"host": host, "base_url": f"http://{host}/", "templates": [], "connectors": [], "pages": []},
                         None, [], 0.0, status="candidate")
    store.activate(host, version, reason="test")
    script = tmp_path / "shape_script.py"
    script.write_text("def run(page, params):\n    return params\n", encoding="utf-8")
    contract = {"task_kind": "extract_value", "effect_class": "read_only", "start_url": f"http://{host}/{item}"}
    key = store.save_shape(host, "read the price for {item}", None, {"item": item}, str(script), {"kind": "str"},
                           f"read the price for {item}", step_contract=contract)
    assert key
    store.index_task(host, f"read the price for {item}", key, {"item": item},
                     {"kind": "str", "_start_url": f"http://{host}/{item}"})
    return key, actions_api.action_id_for(host, key)


def test_goal_spec_validates_max_finish_repairs():
    assert GoalSpec("goal", max_finish_repairs=0).max_finish_repairs == 0
    with pytest.raises(TypeError):
        GoalSpec("goal", max_finish_repairs=True)
    with pytest.raises(TypeError):
        GoalSpec("goal", max_finish_repairs=1.5)
    with pytest.raises(ValueError):
        GoalSpec("goal", max_finish_repairs=-1)
    assert Diagnostic.__name__ == "Diagnostic"


def test_refused_literal_finish_gets_diagnostic_then_repaired_finish_completes_and_saves_plan():
    bad = {"actions": [
        leaf(),
        finish({"answer": "copied literal"}, ["read"]),
    ]}
    fake = planner([bad, grounded_repair_plan()])

    def solve(spec, model, **kwargs):
        return receipt(spec, {"price": 5})

    result = triage("read one.test and return the price", complete=fake, solve_step=solve)

    assert result.status == "completed", result.reason
    assert result.result == {"answer": 5}
    diagnostics = result.metadata["diagnostics"]
    assert diagnostics["finish_repairs_used"] == 1
    assert diagnostics["classes"]["finish_wiring"] == 1
    assert result.metadata["plan_save"] == "saved"
    finish_traces = [t for t in result.traces if t["action_type"] == "finish"]
    assert [t["status"] for t in finish_traces] == ["failed", "ok"]
    assert finish_traces[0]["diagnostic"]["class"] == "finish_wiring"
    assert finish_traces[0]["diagnostic"]["details"]["kind"] == "ungrounded_literal"
    assert "finish_wiring" in fake.state["prompts"][1]
    assert "@read.output" in fake.state["prompts"][1]


def test_refused_bad_reference_finish_gets_resolution_diagnostic_then_repair_completes():
    bad = {"actions": [
        leaf(),
        finish({"answer": "@read.output.missing"}, ["read"]),
    ]}
    fake = planner([bad, grounded_repair_plan()])

    result = triage("read one.test and return the price", complete=fake,
                    solve_step=lambda spec, model, **kw: receipt(spec, {"price": 7}))

    assert result.status == "completed", result.reason
    failed = next(t for t in result.traces if t["action_type"] == "finish" and t["status"] == "failed")
    assert failed["diagnostic"]["details"]["kind"] == "resolution_error"
    assert "@read.output" in json.dumps(failed["diagnostic"])


def test_refused_bad_sources_finish_gets_source_diagnostic_then_repair_completes():
    bad_finish = finish({"answer": "@read.output.price"}, ["read", "missing-source"], depends_on=["read"])
    bad = {"actions": [leaf(), bad_finish]}
    repair = {"actions": [finish({"answer": "@read.output.price"}, ["read"])]}
    fake = planner([bad, repair])

    result = triage("read one.test and return the price", complete=fake,
                    solve_step=lambda spec, model, **kw: receipt(spec, {"price": 9}))

    assert result.status == "completed", result.reason
    failed = next(t for t in result.traces if t["action_type"] == "finish" and t["status"] == "failed")
    assert failed["diagnostic"]["details"]["kind"] == "bad_sources"
    assert failed["diagnostic"]["details"]["bad_sources"] == ["missing-source"]


def test_repeated_identical_bad_finish_fails_closed_without_false_accept():
    bad = {"actions": [
        leaf(),
        finish({"answer": "copied literal"}, ["read"]),
    ]}

    repeated_finish = {"actions": [finish({"answer": "copied literal"}, ["read"])]}
    result = triage("read one.test and return the price", complete=planner([bad, repeated_finish]),
                    solve_step=lambda spec, model, **kw: receipt(spec, {"price": 5}))

    assert result.status == "abstained"
    assert result.result is None
    assert "literal or ungrounded" in result.reason
    assert result.metadata["diagnostics"]["finish_repairs_used"] == 1
    failed_finishes = [t for t in result.traces if t["action_type"] == "finish" and t["status"] == "failed"]
    assert len(failed_finishes) == 2


def test_distinct_bad_finish_stops_when_max_finish_repairs_is_exhausted():
    first = {"actions": [leaf(), finish({"answer": "copied literal"}, ["read"])]}
    second = {"actions": [finish({"answer": 42}, ["read"])]}
    goal = GoalSpec("read one.test and return the price", max_finish_repairs=1)

    result = triage(goal, complete=planner([first, second]),
                    solve_step=lambda spec, model, **kw: receipt(spec, {"price": 5}))

    assert result.status == "abstained"
    assert result.result is None
    assert "literal or ungrounded" in result.reason
    assert result.metadata["diagnostics"]["finish_repairs_used"] == 1
    assert len([t for t in result.traces if t["action_type"] == "finish" and t["status"] == "failed"]) == 2


def test_refused_finish_does_not_count_as_progress_or_reset_no_progress_streak():
    bad = {"actions": [finish({"answer": "copied literal"}, [])]}
    engine = CompassEngine(complete=planner([bad]), solve_step=lambda spec, model, **kw: receipt(spec, {"price": 5}))
    result = engine.run(GoalSpec("answer from one.test", no_progress_turns=1))

    assert result.status == "abstained"
    assert "literal or ungrounded" in result.reason or "no successful verified leaf" in result.reason
    assert engine._progress_total() == 0
    assert engine._no_progress_streak == 1
    assert result.metadata["diagnostics"]["finish_repairs_used"] == 1


def test_unparameterisable_call_action_blocks_repeat_without_leaf_and_run_step_recovers(tmp_path):
    _key, action_id = seed_shape(tmp_path)
    first = {"actions": [
        {"type": "call_action", "id": "call", "action_id": action_id, "params": {"item": "table"}},
    ]}
    repeat = {"actions": [
        {"type": "call_action", "id": "call-again", "action_id": action_id, "params": {"item": "table"}},
    ]}
    recovery = {"actions": [
        leaf("read", "read the price for table", "table"),
        finish({"answer": "@read.output.price"}, ["read"]),
    ]}
    fake = planner([first, repeat, recovery])
    calls = []

    def solve(spec, model, **kwargs):
        calls.append(spec.id)
        if spec.id == "call":
            return receipt(spec, status="failed", errors=["shape is not parameterisable for table"],
                           evidence={"requests": [{"method": "GET", "url": spec.start_url}]})
        return receipt(spec, {"price": 12})

    result = triage("get the table price from one.test", complete=fake, solve_step=solve)

    assert result.status == "completed", result.reason
    assert result.result == {"answer": 12}
    assert calls == ["call", "read"]
    assert result.metadata["diagnostics"]["classes"]["unparameterisable_action"] == 2
    repeat_trace = next(t for t in result.traces if t["action_id"] == "call-again")
    assert repeat_trace["status"] == "failed"
    assert repeat_trace["receipt"] is None
    assert repeat_trace["diagnostic"]["class"] == "unparameterisable_action"
    assert "use run_step instead" in repeat_trace["error"]


def test_readonly_timeout_retries_once_preserving_both_receipts_and_then_completes():
    plan = {"actions": [
        leaf(),
        finish({"answer": "@read.output.price"}, ["read"]),
    ]}
    calls = []

    def solve(spec, model, **kwargs):
        calls.append(spec.id)
        if len(calls) == 1:
            return receipt(spec, status="failed", errors=["CallTimedOut: read operation timed out"],
                           evidence={"requests": [{"method": "GET", "url": spec.start_url}]})
        return receipt(spec, {"price": 5}, evidence={"requests": [{"method": "GET", "url": spec.start_url}]})

    result = triage("read one.test and return the price", complete=planner([plan]), solve_step=solve)

    assert result.status == "completed", result.reason
    assert calls == ["read", "read"]
    assert result.metadata["diagnostics"]["readonly_retries_used"] == 1
    assert len(result.receipts) == 2
    assert result.receipts[0]["status"] == "failed"
    assert result.receipts[1]["status"] == "ok"
    traces = [t for t in result.traces if t["action_id"] == "read"]
    assert [t["status"] for t in traces] == ["failed", "ok"]
    assert traces[0]["diagnostic"]["class"] == "transient_timeout"
    assert result.metadata["plan_save"] == "saved"


def test_repeated_readonly_timeout_is_retried_only_once():
    plan = {"actions": [leaf()]}
    stop = {"actions": [{"type": "abstain", "id": "stop", "result": None}]}
    calls = []

    def solve(spec, model, **kwargs):
        calls.append(spec.id)
        return receipt(spec, status="failed", errors=["CallTimedOut: read operation timed out"],
                       evidence={"requests": [{"method": "GET", "url": spec.start_url}]})

    result = triage("read one.test and return the price", complete=planner([plan, stop]), solve_step=solve)

    assert result.status == "abstained"
    assert calls == ["read", "read"]
    assert result.metadata["diagnostics"]["readonly_retries_used"] == 1
    assert len(result.receipts) == 2


@pytest.mark.parametrize("evidence", [
    {"requests_lost": True},
    {"requests": [{"method": "POST", "url": "http://one.test/item", "kind": "xhr"}]},
])
def test_readonly_timeout_never_retries_when_audit_is_unsafe(evidence):
    plan = {"actions": [leaf()]}
    stop = {"actions": [{"type": "abstain", "id": "stop", "result": None}]}
    calls = []

    def solve(spec, model, **kwargs):
        calls.append(spec.id)
        return receipt(spec, status="failed", errors=["CallTimedOut: read operation timed out"], evidence=evidence)

    result = triage("read one.test and return the price", complete=planner([plan, stop]), solve_step=solve)

    assert result.status == "abstained"
    assert calls == ["read"]
    assert result.metadata["diagnostics"]["readonly_retries_used"] == 0
    assert len(result.receipts) == 1


def test_session_write_timeout_never_auto_retries():
    write_leaf = dict(leaf("write", "mark the item as reviewed", "item"), task_kind="mutate", effect_class="session_write")
    plan = {"actions": [write_leaf]}
    stop = {"actions": [{"type": "abstain", "id": "stop", "result": None}]}
    calls = []

    def solve(spec, model, **kwargs):
        calls.append(spec.id)
        return receipt(spec, status="failed", errors=["CallTimedOut: write operation timed out"],
                       evidence={"requests": [{"method": "GET", "url": spec.start_url}]})

    engine = CompassEngine(complete=planner([plan, stop]), solve_step=solve,
                           session_factory=lambda: "test-session")
    result = engine.run(GoalSpec("mark the item as reviewed on one.test", granted_hosts=["one.test"]))

    assert result.status == "abstained"
    assert calls[0] == "write"
    assert calls.count("write") == 1
    assert result.metadata["diagnostics"]["readonly_retries_used"] == 0
    assert result.receipts[0]["status"] == "failed"


def test_transient_planner_cli_timeout_retries_once_and_recovers():
    plan = {"actions": [
        leaf(),
        finish({"answer": "@read.output.price"}, ["read"]),
    ]}
    calls = {"count": 0}

    def complete(model, system, prompt, json_schema=None, timeout_s=180):
        calls["count"] += 1
        if calls["count"] == 1:
            raise providers._CliTimedOut("planner CLI timed out")
        return {"json": plan, "text": "", "usd": 0.0, "latency_s": 0.0, "attempts": 1}

    result = triage("read one.test and return the price", complete=complete,
                    solve_step=lambda spec, model, **kw: receipt(spec, {"price": 5}))

    assert result.status == "completed", result.reason
    assert calls["count"] == 2
    assert result.metadata["diagnostics"]["planner_retries_used"] == 1


def test_repeated_planner_cli_timeout_is_retried_only_once():
    calls = {"count": 0}

    def complete(model, system, prompt, json_schema=None, timeout_s=180):
        calls["count"] += 1
        raise providers._CliTimedOut("planner CLI timed out")

    result = triage("read one.test and return the price", complete=complete,
                    solve_step=lambda spec, model, **kw: receipt(spec, {"price": 5}))

    assert result.status == "failed"
    assert calls["count"] == 2
    assert result.metadata["diagnostics"]["planner_retries_used"] == 1


@pytest.mark.parametrize("error", [
    llm.BudgetExceeded("budget cap exceeded"),
    providers.ToolUseDetected("tool use detected"),
])
def test_budget_and_tool_use_planner_errors_never_retry(error):
    calls = {"count": 0}

    def complete(model, system, prompt, json_schema=None, timeout_s=180):
        calls["count"] += 1
        raise error

    result = triage("read one.test and return the price", complete=complete,
                    solve_step=lambda spec, model, **kw: receipt(spec, {"price": 5}))

    assert result.status == "failed"
    assert calls["count"] == 1
    assert result.metadata["diagnostics"]["planner_retries_used"] == 0


def test_external_block_records_blocked_host_and_shows_it_to_next_planner_turn():
    first = {"actions": [leaf()]}
    stop = {"actions": [{"type": "abstain", "id": "stop", "result": None, "reason": "externally blocked"}]}
    fake = planner([first, stop])
    calls = []

    def solve(spec, model, **kwargs):
        calls.append(spec.id)
        return receipt(spec, status="external", errors=["bot challenge captcha blocked the page"],
                       evidence={"requests": [{"method": "GET", "url": spec.start_url}]})

    result = triage("read one.test and return the price", complete=fake, solve_step=solve)

    assert result.status == "abstained"
    assert calls == ["read"]
    diagnostics = result.metadata["diagnostics"]
    assert diagnostics["blocked_hosts"] == ["one.test"]
    assert diagnostics["classes"]["external_block"] == 1
    assert '"blocked_hosts"' in fake.state["prompts"][1]
    assert "one.test" in fake.state["prompts"][1]
    failure = next(t for t in result.traces if t["action_id"] == "read")
    assert failure["diagnostic"]["class"] == "external_block"
