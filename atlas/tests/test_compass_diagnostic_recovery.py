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
    if evidence is None:
        evidence = {"requests": [{"method": "GET", "url": spec.start_url}]}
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
        evidence=dict(evidence),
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
    assert len([t for t in result.traces if t["action_type"] == "finish" and t["status"] == "failed"]) >= 2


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
            exc = providers._CliTimedOut("planner CLI timed out")
            exc.unaudited = False
            exc.retryable = True
            raise exc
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
        exc = providers._CliTimedOut("planner CLI timed out")
        exc.unaudited = False
        exc.retryable = True
        raise exc

    result = triage("read one.test and return the price", complete=complete,
                    solve_step=lambda spec, model, **kw: receipt(spec, {"price": 5}))

    assert result.status == "failed"
    assert calls["count"] == 2
    assert result.metadata["diagnostics"]["planner_retries_used"] == 1


def test_unaudited_planner_cli_timeout_never_retries_and_counts_one_physical_call():
    calls = {"count": 0}

    def complete(model, system, prompt, json_schema=None, timeout_s=180):
        calls["count"] += 1
        exc = providers._CliTimedOut("planner CLI timed out")
        exc.attempts = 0  # the engine must still count the post-launch physical attempt
        raise exc

    result = triage("read one.test and return the price", complete=complete,
                    solve_step=lambda spec, model, **kw: receipt(spec, {"price": 5}))

    assert result.status == "failed"
    assert calls["count"] == 1
    assert result.planner_calls == 1
    assert result.metadata["planner_calls_physical"] == 1
    assert result.metadata["planner_attempts"] == 1
    assert result.metadata["diagnostics"]["planner_retries_used"] == 0


def test_max_turns_one_is_a_physical_planner_call_ceiling():
    calls = {"count": 0}

    def complete(model, system, prompt, json_schema=None, timeout_s=180):
        calls["count"] += 1
        exc = providers._CliTimedOut("planner CLI timed out")
        exc.unaudited = False
        exc.retryable = True
        raise exc

    goal = GoalSpec("read one.test and return the price", sanity_max_turns=1)
    result = triage(goal, complete=complete, solve_step=lambda spec, model, **kw: receipt(spec, {"price": 5}))

    assert result.status == "failed"
    assert calls["count"] == 1
    assert result.planner_calls == 1
    assert result.metadata["planner_calls_physical"] == 1
    assert result.metadata["diagnostics"]["planner_retries_used"] == 0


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


def test_missing_raw_request_audit_never_allows_readonly_retry():
    plan = {"actions": [leaf()]}
    stop = {"actions": [{"type": "abstain", "id": "stop", "result": None}]}
    calls = []

    def solve(spec, model, **kwargs):
        calls.append(spec.id)
        raw = receipt(spec, status="failed", errors=["CallTimedOut: read operation timed out"],
                      evidence={"requests": [{"method": "GET", "url": spec.start_url}]}).to_dict()
        raw["evidence"].pop("requests", None)  # normalization must not turn a missing audit into an empty audit
        return raw

    result = triage("read one.test and return the price", complete=planner([plan, stop]), solve_step=solve)

    assert result.status == "abstained"
    assert calls == ["read"]
    assert result.metadata["diagnostics"]["readonly_retries_used"] == 0
    assert result.metadata["leaf_audit"]["unclean_attempts"] == 1


def test_missing_raw_request_audit_blocks_plan_save_after_normalization(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
    monkeypatch.setattr(store, "DB_URL", None)
    plan = {"actions": [leaf(), finish({"answer": "@read.output.price"}, ["read"])]}

    def solve(spec, model, **kwargs):
        raw = receipt(spec, {"price": 5}, evidence={"requests": [{"method": "GET", "url": spec.start_url}]}).to_dict()
        raw["evidence"].pop("requests", None)
        return raw

    result = triage("read one.test and return the price", complete=planner([plan]), solve_step=solve)

    assert result.status == "completed", result.reason
    assert result.metadata["plan_save"] == "ineligible:leaf_attempt_audit_unclean"
    assert result.metadata["leaf_audit"]["unclean_attempts"] == 1


def test_repair_cannot_turn_contradicted_null_into_completed_by_dropping_citation():
    first = {"actions": [
        leaf("product", "read Product A"),
        finish({"price": None}, ["product"]),
    ]}
    dropped = {"actions": [finish({"price": None}, [])]}

    def solve(spec, model, **kwargs):
        return receipt(spec, {"title": "Product A", "price": 9})

    result = triage("find Product A and report price", complete=planner([first, dropped]), solve_step=solve,
                    plan_reuse=False)

    assert result.status == "abstained"
    assert result.result is None
    assert len([t for t in result.traces if t["action_type"] == "finish" and t["status"] == "failed"]) >= 2


def test_post_refusal_abstain_with_ungrounded_literal_payload_is_withheld():
    first = {"actions": [leaf(), finish({"answer": "copied literal"}, ["read"])]}
    escape = {"actions": [{"type": "abstain", "id": "stop", "result": {"answer": 5}, "reason": "insufficient evidence"}]}

    result = triage("read one.test and return the price", complete=planner([first, escape]),
                    solve_step=lambda spec, model, **kw: receipt(spec, {"price": 5}), plan_reuse=False)

    assert result.status == "abstained"
    assert result.result is None
    assert "ungrounded" in (result.reason or "")


def test_discarded_replay_trace_cannot_be_cited_as_leaf_evidence():
    from atlas.compass.models import StepTrace

    engine = CompassEngine(complete=planner({"actions": []}), solve_step=lambda s, m, **k: receipt(s, None))
    engine._reset_run_state(commit_approved=False)
    action = {"type": "run_step", "id": "old", "task": "read", "site": "one.test"}
    verified = {"ok": True, "verified": True, "output": {"price": 5}, "evidence_status": "discarded_not_evidence"}
    engine.traces.append(StepTrace(action_id="old", action_type="run_step", status="ok", host="one.test",
                                   action={**action, "replay_discarded": True}, receipt=verified,
                                   output={"price": 5}))
    assert engine._cited_leaf_evidence({"old"}) == []

    active = dict(verified)
    active.pop("evidence_status", None)
    engine.traces.append(StepTrace(action_id="old", action_type="run_step", status="ok", host="one.test",
                                   action=action, receipt=active, output={"price": 5}))
    assert engine._cited_leaf_evidence({"old"})[0][1]["output"] == {"price": 5}


def test_readonly_retry_consumes_leaf_step_budget_before_dispatch():
    plan = {"actions": [leaf()]}
    stop = {"actions": [{"type": "abstain", "id": "stop", "result": None}]}
    calls = []

    def solve(spec, model, **kwargs):
        calls.append(spec.id)
        return receipt(spec, status="failed", errors=["CallTimedOut: read operation timed out"],
                       evidence={"requests": [{"method": "GET", "url": spec.start_url}]})

    result = triage("read one.test and return the price", max_steps=1, complete=planner([plan, stop]), solve_step=solve)

    assert calls == ["read"]
    assert result.metadata["diagnostics"]["readonly_retries_used"] == 0
    assert result.status in {"failed", "abstained"}


def test_failed_replay_rollback_does_not_replenish_retry_allowances():
    engine = CompassEngine(complete=planner({"actions": []}), solve_step=lambda s, m, **k: receipt(s, None))
    engine._reset_run_state(commit_approved=False)
    engine._readonly_retries_used = 1
    engine._planner_retries_used = 1
    engine._planner_attempts = 2
    snapshot = engine._replay_evidence_snapshot()
    engine._readonly_retries_used = 0
    engine._planner_retries_used = 0
    engine._planner_attempts = 0
    engine._discard_replay_evidence(snapshot)
    assert engine._readonly_retries_used == 0
    assert engine._planner_retries_used == 0
    assert engine._planner_attempts == 0


def test_unsatisfied_finish_dependency_fails_closed_without_finish_repairs():
    plan = {"actions": [finish({"answer": None}, [], depends_on=["missing"])]}
    goal = GoalSpec("answer from one.test", max_finish_repairs=0)

    result = triage(goal, complete=planner([plan]), solve_step=lambda spec, model, **kw: receipt(spec, {}))

    assert result.status == "abstained"
    assert result.result is None
    assert "dependencies not satisfied" in (result.reason or "")
    failed = [t for t in result.traces if t["action_type"] == "finish" and t["status"] == "failed"]
    assert len(failed) == 1
    assert failed[0]["diagnostic"]["class"] in {"finish_wiring", "no_leaf_evidence"}


def test_finish_sources_fingerprint_is_canonical_for_order_and_duplicates():
    first = {"actions": [
        leaf("a", "read a"), leaf("b", "read b"),
        finish({"answer": "copied literal"}, ["b", "a"], depends_on=["a", "b"]),
    ]}
    second = {"actions": [finish({"answer": "copied literal"}, ["a", "b", "b"], depends_on=["a", "b"])]}

    def solve(spec, model, **kwargs):
        return receipt(spec, {"price": 5})

    result = triage("read prices", complete=planner([first, second]), solve_step=solve, plan_reuse=False)

    assert result.status == "abstained"
    assert result.metadata["diagnostics"]["finish_repairs_used"] == 1
    assert len([t for t in result.traces if t["action_type"] == "finish" and t["status"] == "failed"]) == 2


def test_unparameterisable_guard_is_scoped_to_exact_binding(tmp_path):
    _key, action_id = seed_shape(tmp_path)
    bad = {"actions": [{"type": "call_action", "id": "bad", "action_id": action_id, "params": {"item": "table"}}]}
    donor = {"actions": [
        {"type": "call_action", "id": "good", "action_id": action_id, "params": {"item": "chair"}},
        finish({"answer": "@good.output.price"}, ["good"], depends_on=["good"]),
    ]}
    calls = []

    def solve(spec, model, **kwargs):
        calls.append(spec.id)
        if spec.id == "bad":
            return receipt(spec, status="failed", errors=["shape is not parameterisable for table"],
                           evidence={"requests": [{"method": "GET", "url": spec.start_url}]})
        return receipt(spec, {"price": 12}, evidence={"requests": [{"method": "GET", "url": spec.start_url}]})

    result = triage("get the chair price", complete=planner([bad, donor]), solve_step=solve)

    assert result.status == "completed", result.reason
    assert result.result == {"answer": 12}
    assert calls == ["bad", "good"]




def test_unsafe_unparameterisable_failure_is_not_exempted_from_read_dedupe(tmp_path):
    _key, action_id = seed_shape(tmp_path)
    bad = {"actions": [{"type": "call_action", "id": "bad", "action_id": action_id, "params": {"item": "table"}}]}
    stop = {"actions": [{"type": "abstain", "id": "stop", "result": None}]}

    def solve(spec, model, **kwargs):
        return receipt(spec, status="failed", errors=["shape is not parameterisable for table"],
                       evidence={"requests": [{"method": "POST", "url": spec.start_url, "kind": "xhr"}]})

    engine = CompassEngine(complete=planner([bad, stop]), solve_step=solve)
    result = engine.run(GoalSpec("get the table price", plan_reuse=False))
    assert result.status == "abstained"
    assert engine._read_failure_fingerprints


def test_clean_unparameterisable_failure_is_exempted_from_read_dedupe(tmp_path):
    _key, action_id = seed_shape(tmp_path)
    bad = {"actions": [{"type": "call_action", "id": "bad", "action_id": action_id, "params": {"item": "table"}}]}
    stop = {"actions": [{"type": "abstain", "id": "stop", "result": None}]}

    def solve(spec, model, **kwargs):
        return receipt(spec, status="failed", errors=["shape is not parameterisable for table"],
                       evidence={"requests": [{"method": "GET", "url": spec.start_url}]})

    engine = CompassEngine(complete=planner([bad, stop]), solve_step=solve)
    result = engine.run(GoalSpec("get the table price", plan_reuse=False))
    assert result.status == "abstained"
    assert not engine._read_failure_fingerprints


def test_planner_context_caps_urls_hosts_and_total_size():
    from atlas.compass.models import StepTrace

    engine = CompassEngine(complete=planner({"actions": []}), solve_step=lambda s, m, **k: receipt(s, None))
    engine._reset_run_state(commit_approved=False)
    huge_url = "http://one.test/" + "x" * 10000
    engine.traces.append(StepTrace(
        action_id="read", action_type="run_step", status="failed", host="one.test",
        action={"type": "run_step", "id": "read"}, error="failed",
        receipt={"ok": False, "verified": False, "final_url": huge_url, "errors": ["failed"]},
    ))
    engine._blocked_hosts.update(["not a host", "http://evil.test/path"] + [f"h{i}.test" for i in range(80)])
    ctx = engine._planner_prompt(GoalSpec("read one.test " + "goal " * 1000))
    assert len(ctx) <= 24000
    assert huge_url not in ctx
    assert "not a host" not in ctx and "http://evil.test/path" not in ctx
    assert ctx.count(".test") < 100


def test_available_finish_refs_only_active_verified_leaf_or_grounded_compute():
    from atlas.compass.models import StepTrace

    engine = CompassEngine(complete=planner({"actions": []}), solve_step=lambda s, m, **k: receipt(s, None))
    engine._reset_run_state(commit_approved=False)
    engine.values.update({
        "leaf": {"status": "ok", "type": "run_step", "verified": True},
        "inspect": {"status": "ok", "type": "inspect_site", "verified": True},
        "compute": {"status": "ok", "type": "compute", "grounded": True},
        "badcompute": {"status": "ok", "type": "compute", "grounded": False},
    })
    for action_id, typ in (("leaf", "run_step"), ("inspect", "inspect_site"), ("compute", "compute"), ("badcompute", "compute")):
        engine.traces.append(StepTrace(action_id=action_id, action_type=typ, status="ok",
                                       action={"type": typ}, output=None))
    assert set(engine._available_finish_refs()) == {"@leaf.output", "@compute.output"}
    engine.traces.append(StepTrace(action_id="leaf", action_type="run_step", status="ok",
                                   action={"type": "run_step", "replay_discarded": True}, output=None))
    assert "@leaf.output" not in engine._available_finish_refs()


def test_typed_execution_receipt_missing_request_audit_never_allows_readonly_retry():
    plan = {"actions": [leaf()]}
    stop = {"actions": [{"type": "abstain", "id": "stop", "result": None}]}
    calls = []

    def solve(spec, model, **kwargs):
        calls.append(spec.id)
        return receipt(spec, status="failed", errors=["CallTimedOut: read operation timed out"], evidence={})

    result = triage("read one.test and return the price", complete=planner([plan, stop]), solve_step=solve)

    assert result.status == "abstained"
    assert calls == ["read"]
    assert result.metadata["diagnostics"]["readonly_retries_used"] == 0
    assert result.metadata["leaf_audit"]["unclean_attempts"] == 1
    assert result.metadata["leaf_audit"]["unclean"][0]["reason"] == "missing_request_audit"


def test_typed_execution_receipt_explicit_empty_request_audit_can_save_plan(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
    monkeypatch.setattr(store, "DB_URL", None)
    plan = {"actions": [leaf(), finish({"answer": "@read.output.price"}, ["read"])]}

    def solve(spec, model, **kwargs):
        return receipt(spec, {"price": 5}, evidence={"requests": []})

    result = triage("read one.test and return the price", complete=planner([plan]), solve_step=solve)

    assert result.status == "completed", result.reason
    assert result.metadata["leaf_audit"]["unclean_attempts"] == 0
    assert result.metadata["plan_save"] == "saved"


def test_passive_browser_side_effect_without_request_audit_is_not_clean():
    plan = {"actions": [leaf(), finish({"answer": "@read.output.price"}, ["read"])]}

    def solve(spec, model, **kwargs):
        out = receipt(spec, {"price": 5}, evidence={"cookie_change": True})
        return out

    engine = CompassEngine(complete=planner([plan]), solve_step=solve)
    result = engine.run(GoalSpec("read one.test and return the price", plan_reuse=False))

    assert result.status == "completed", result.reason
    assert engine._leaf_attempt_audits[0]["clean"] is False
    assert engine._leaf_attempt_audits[0]["reason"] == "missing_request_audit"


def test_plan_replay_rejects_leaf_whose_physical_audit_is_unclean(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
    monkeypatch.setattr(store, "DB_URL", None)
    goal = "get replay guarded answer"

    def solve(spec, model, **kwargs):
        if spec.id.startswith("planreplay"):
            return receipt(spec, "answer", evidence={})
        return receipt(spec, "answer")

    first = triage(goal, complete=planner([{"actions": [
        leaf(task="read answer"),
        finish({"answer": "@read.output"}, ["read"]),
    ]}]), solve_step=solve)
    assert first.status == "completed", first.reason
    assert first.metadata["plan_save"] == "saved"

    def forbidden_planner(*args, **kwargs):
        raise AssertionError("an unclean replay attempt must not become a cache hit or fall back to planning")

    engine = CompassEngine(complete=forbidden_planner, solve_step=solve)
    second = engine.run(GoalSpec(goal))

    assert second.status == "failed"
    assert second.result is None
    assert second.metadata["plan_reuse"] == "failed"
    assert "unexpected write side effect" in (second.reason or "")
    assert engine._unsafe_replay_operation_keys
    assert engine._leaf_attempt_audits[0]["clean"] is False


def test_finish_null_is_contradicted_by_row_name_alias_when_id_is_present():
    plan = {"actions": [
        leaf("rows", "read Product A", "rows"),
        finish({"price": None}, ["rows"]),
    ]}

    def solve(spec, model, **kwargs):
        return receipt(spec, [{"id": 123, "name": "Product A", "price": 9}])

    result = triage("find Product A and report price", complete=planner([plan]), solve_step=solve,
                    plan_reuse=False, max_finish_repairs=0)

    assert result.status == "abstained"
    assert result.result is None
    assert "literal or ungrounded" in (result.reason or "")


def test_abstain_with_wrong_subject_price_payload_is_withheld_after_finish_refusal():
    wrong_price = "@read.output.otherproduct.price"
    first = {"actions": [leaf(), finish({"price": wrong_price}, ["read"])]}
    escape = {"actions": [{"type": "abstain", "id": "stop", "result": {"price": wrong_price},
                           "sources": ["read"], "reason": "insufficient evidence"}]}

    def solve(spec, model, **kwargs):
        return receipt(spec, {"otherproduct": {"price": 5}})

    result = triage("find Product A and report price", complete=planner([first, escape]), solve_step=solve,
                    plan_reuse=False)

    assert result.status == "abstained"
    assert result.result is None
    assert "not the requested subject" in (result.reason or "")


def test_abstain_null_not_found_without_verified_absence_evidence_is_withheld():
    plan = {"actions": [{"type": "abstain", "id": "stop", "result": None, "reason": "Product A not found"}]}

    result = triage("find Product A", complete=planner([plan]),
                    solve_step=lambda spec, model, **kw: receipt(spec, []), plan_reuse=False)

    assert result.status == "abstained"
    assert result.result is None
    assert "verified target-specific absence evidence" in (result.reason or "")


def test_abstain_not_found_with_verified_absence_evidence_is_allowed():
    search = {
        "type": "run_step", "id": "search", "task": "search for Product A",
        "site": "one.test", "start_url": "http://one.test/search",
    }
    plan = {"actions": [
        search,
        {"type": "abstain", "id": "stop", "result": {"found": False}, "sources": ["search"],
         "depends_on": ["search"], "reason": "Product A not found"},
    ]}

    result = triage("find Product A", complete=planner([plan]),
                    solve_step=lambda spec, model, **kw: receipt(spec, []), plan_reuse=False)

    assert result.status == "not_found", result.reason
    assert result.result == {"found": False}


def test_planner_receives_remaining_physical_call_allowance_as_max_attempts():
    seen = []
    responses = [
        {"actions": [leaf()]},
        {"actions": [{"type": "abstain", "id": "stop", "result": None}]},
    ]
    state = {"i": 0}

    def complete(model, system, prompt, json_schema=None, timeout_s=180, max_attempts=None):
        seen.append(max_attempts)
        response = responses[min(state["i"], len(responses) - 1)]
        state["i"] += 1
        return {"json": response, "text": "", "usd": 0.0, "latency_s": 0.0, "attempts": 1}

    result = triage("read one.test and return the price", max_turns=5, complete=complete,
                    solve_step=lambda spec, model, **kw: receipt(spec, {"price": 5}), plan_reuse=False,
                    max_abstain_audits=0)

    assert result.status == "abstained"
    assert seen == [5, 4]


def test_pre_dispatch_evidence_with_recorded_post_is_still_deduped(tmp_path):
    _key, action_id = seed_shape(tmp_path)
    bad = {"actions": [{"type": "call_action", "id": "bad", "action_id": action_id, "params": {"item": "table"}}]}
    stop = {"actions": [{"type": "abstain", "id": "stop", "result": None}]}

    def solve(spec, model, **kwargs):
        return receipt(
            spec, status="failed", errors=["shape is not parameterisable for table"],
            evidence={
                "pre_dispatch": True,
                "not_dispatched": True,
                "requests": [{"method": "POST", "url": spec.start_url, "kind": "xhr"}],
            },
        )

    engine = CompassEngine(complete=planner([bad, stop]), solve_step=solve)
    result = engine.run(GoalSpec("get the table price", plan_reuse=False))

    assert result.status == "abstained"
    assert engine._leaf_attempt_audits[0]["clean"] is False
    assert engine._read_failure_fingerprints


def test_browsing_script_actions_with_clean_get_audit_saves_plan_but_failed_attempt_still_never_retries(
    tmp_path, monkeypatch
):
    """Normal read-only browsing (Page.goto / Locator.click) with a complete GET-only audit saves to plan_cache,
    while a failed leaf with script_actions still never auto-retries."""
    monkeypatch.setenv("ATLAS_PLAN_CACHE_DIR", str(tmp_path / "plans"))

    calls = {"ok": 0, "fail": 0}

    def solve_ok(spec, model, **kw):
        calls["ok"] += 1
        return receipt(
            spec,
            output={"price": "51.77"},
            actions=["Page.goto", "Locator.click"],
            evidence={"requests": [{"method": "GET", "url": spec.start_url}]},
        )

    plan = {"actions": [
        {"type": "run_step", "id": "read", "site": "books.test", "start_url": "http://books.test/book",
         "task": "read book price"},
        {"type": "finish", "id": "done", "result": {"price": "@read.output.price"},
         "depends_on": ["read"], "sources": ["read"]},
    ]}
    first = CompassEngine(complete=planner([plan]), solve_step=solve_ok).run(GoalSpec("read book price"))
    assert first.status == "completed"
    assert first.metadata.get("plan_save") == "saved"
    second = CompassEngine(complete=planner([]), solve_step=solve_ok).run(GoalSpec("read book price"))
    assert second.status == "completed"
    assert second.metadata.get("plan_reuse") == "hit"
    assert second.planner_calls == 0

    def solve_fail(spec, model, **kw):
        calls["fail"] += 1
        return receipt(
            spec,
            status="failed",
            verified=False,
            output=None,
            actions=["Page.goto", "Locator.click"],
            errors=["ReadTimeoutError: timed out"],
            evidence={"requests": [{"method": "GET", "url": spec.start_url}]},
        )

    abstain = {"actions": [{"type": "abstain", "id": "stop", "reason": "timed out"}]}
    failed = CompassEngine(
        complete=planner([plan, abstain]),
        solve_step=solve_fail,
    ).run(GoalSpec("read book price with timeout", plan_reuse=False))
    assert failed.status == "abstained"
    assert calls["fail"] == 1
    assert failed.metadata["diagnostics"]["readonly_retries_used"] == 0


def test_form_navigation_with_browsing_script_actions_saves_plan_and_tracker_helper_stays_narrow(
    tmp_path, monkeypatch
):
    """A verified read_only leaf with Page.goto/Locator.click + classified form_navigation POST saves to plan_cache,
    while url_is_third_party_tracker matches known third-party trackers (incl. /j/collect) and rejects same-site/unknown."""
    from atlas.contract import url_is_third_party_tracker

    assert url_is_third_party_tracker(
        "https://www.google-analytics.com/j/collect?v=1&dl=https%3A%2F%2Fscrapethissite.com",
        "https://www.scrapethissite.com/pages/forms/",
    )
    assert url_is_third_party_tracker(
        "https://pagead2.googlesyndication.com/ccm/collect?en=page_view",
        "https://webscraper.io/test-sites/e-commerce/static",
    )
    assert url_is_third_party_tracker(
        "https://www.facebook.com/tr/",
        "https://www.scrapethissite.com/pages/ajax-javascript/",
    )
    assert not url_is_third_party_tracker(
        "https://www.scrapethissite.com/collect",
        "https://www.scrapethissite.com/pages/forms/",
    )
    assert not url_is_third_party_tracker(
        "https://payments.example.org/charge",
        "https://www.scrapethissite.com/pages/forms/",
    )

    monkeypatch.setenv("ATLAS_PLAN_CACHE_DIR", str(tmp_path / "plans"))

    def solve(spec, model, **kw):
        return receipt(
            spec,
            output={"flight": "43", "price": 200.98},
            actions=["Page.goto", "Locator.click"],
            evidence={
                "requests": [
                    {"method": "GET", "url": "https://flights.test/"},
                    {"method": "POST", "url": "https://flights.test/reserve.php", "kind": "form_navigation", "sends_slot": True},
                ]
            },
        )

    plan = {"actions": [
        {"type": "run_step", "id": "search", "site": "flights.test", "start_url": "https://flights.test/",
         "task": "find cheapest flight"},
        {"type": "finish", "id": "done", "result": {"price": "@search.output.price"},
         "depends_on": ["search"], "sources": ["search"]},
    ]}
    first = CompassEngine(complete=planner([plan]), solve_step=solve).run(GoalSpec("find cheapest flight"))
    assert first.status == "completed"
    assert first.metadata.get("plan_save") == "saved"
