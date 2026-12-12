"""Offline tests for the bounded Compass abstain auditor."""

import pytest

from atlas.contract import ExecutionReceipt, infer_output_type
from atlas.compass import GoalSpec, triage
from atlas.compass import engine as engine_module


def receipt(spec, output=None, *, status="ok", verified=True, errors=None):
    value = output if status == "ok" else None
    return ExecutionReceipt(
        task_id=spec.id,
        site=spec.site or "",
        task_kind=spec.task_kind,
        effect_class=spec.effect_class,
        status=status,
        verified=verified,
        output=value,
        output_type=infer_output_type(value),
        final_url=spec.start_url,
        final_text=str(output) if output is not None else "",
        session_id=spec.session_id,
        script_actions=[],
        evidence={"requests": [{"method": "GET", "url": spec.start_url or ""}]},
        errors=list(errors if errors is not None else ([] if status == "ok" else ["leaf failed"])),
    )


def queue_planner(responses):
    state = {"prompts": [], "systems": []}

    def complete(model, system, prompt, json_schema=None, timeout_s=180):
        index = len(state["prompts"])
        state["systems"].append(system)
        state["prompts"].append(prompt)
        if index >= len(responses):
            raise AssertionError(f"unexpected planner call {index + 1}")
        return {"json": responses[index], "text": "", "usd": 0.0, "latency_s": 0.0, "attempts": 1}

    complete.state = state
    return complete


def leaf(action_id="read", task="read the price"):
    return {
        "type": "run_step",
        "id": action_id,
        "task": task,
        "site": "one.test",
        "start_url": "http://one.test/item",
    }


def finish(action_id, result, sources, depends_on=None):
    return {
        "type": "finish",
        "id": action_id,
        "result": result,
        "sources": list(sources),
        "depends_on": list(depends_on if depends_on is not None else sources),
    }


def abstain(action_id="abstain", reason="evidence unavailable"):
    return {"type": "abstain", "id": action_id, "result": None, "reason": reason, "sources": []}


def test_audit_alternative_leaf_path_completes_through_normal_verification():
    initial = {"actions": [leaf()]}
    give_up = {"actions": [abstain(reason="the first table extraction failed")]}
    audit_alternative = {
        "decision": "TRY_ALTERNATIVE",
        "reason": "use a smaller extraction of only the price cell",
        "actions": [
            leaf("audit-read", "read only the price cell text"),
            finish("audit-finish", {"answer": "@audit-read.output.price"}, ["audit-read"]),
        ],
    }
    fake = queue_planner([initial, give_up, audit_alternative])
    solve_calls = []

    def solve(spec, model, **kwargs):
        solve_calls.append(spec.id)
        if spec.id == "read":
            return receipt(spec, status="failed", errors=["script error: table missing"])
        return receipt(spec, {"price": 12})

    result = triage("read one.test and return the price", complete=fake, solve_step=solve, plan_reuse=False)

    assert result.status == "completed", result.reason
    assert result.result == {"answer": 12}
    assert solve_calls == ["read", "audit-read"]
    assert len(fake.state["prompts"]) == 3
    assert "ABSTAIN AUDITOR" in fake.state["systems"][2]
    assert "the first table extraction failed" in fake.state["prompts"][2]
    assert "script error: table missing" in fake.state["prompts"][2]
    assert result.metadata["abstain_audit"]["outcome"] == "alternative_completed"
    assert result.metadata["abstain_audit"]["attempts"] == 1


def test_finish_repair_prompt_quotes_exact_refusal_before_audit():
    bad_finish = {"actions": [
        leaf(),
        finish("bad-finish", {"answer": "planner literal"}, ["read"]),
    ]}
    repair = {"actions": [
        {"type": "compute", "id": "repair-calc", "expression": "x + 1",
         "inputs": {"x": "@read.output.price"}, "depends_on": ["read"]},
        finish("repair-finish", {"answer": "@repair-calc.output"}, ["read", "repair-calc"], depends_on=["repair-calc"]),
    ]}
    fake = queue_planner([bad_finish, repair])

    result = triage("read one.test and return price plus one", complete=fake,
                    solve_step=lambda spec, model, **kw: receipt(spec, {"price": 7}),
                    plan_reuse=False, max_abstain_audits=0)

    assert result.status == "completed", result.reason
    assert result.result == {"answer": 8}
    assert len(fake.state["prompts"]) == 2
    assert "finish_refusal_to_repair_exactly" in fake.state["prompts"][1]
    assert "final result contains literal or ungrounded values" in fake.state["prompts"][1]
    assert "ABSTAIN AUDITOR" not in fake.state["systems"][1]


def test_audit_compute_rewrite_uses_verified_receipts_without_new_leaf():
    initial = {"actions": [
        leaf(),
        {"type": "compute", "id": "calc", "expression": "missing_function(x)",
         "inputs": {"x": "@read.output.price"}, "depends_on": ["read"]},
        finish("done", {"answer": "@calc.output"}, ["read", "calc"], depends_on=["calc"]),
    ]}
    audit_alternative = {
        "decision": "TRY_ALTERNATIVE",
        "reason": "rewrite the failed compute over the already verified receipt",
        "actions": [
            {"type": "compute", "id": "audit-calc", "expression": "x + 1",
             "inputs": {"x": "@read.output.price"}, "depends_on": ["read"]},
            finish("audit-finish", {"answer": "@audit-calc.output"}, ["read", "audit-calc"], depends_on=["audit-calc"]),
        ],
    }
    fake = queue_planner([initial, audit_alternative])
    solve_calls = []

    def solve(spec, model, **kwargs):
        solve_calls.append(spec.id)
        return receipt(spec, {"price": 7})

    goal = GoalSpec("read one.test and return price plus one", max_finish_repairs=0, plan_reuse=False)
    result = triage(goal, complete=fake, solve_step=solve)

    assert result.status == "completed", result.reason
    assert result.result == {"answer": 8}
    assert solve_calls == ["read"]
    assert "finish terminal dependencies not satisfied" in fake.state["prompts"][1]
    assert result.metadata["abstain_audit"]["outcome"] == "alternative_completed"


def test_audit_alternative_fabricated_literal_is_still_refused():
    initial = {"actions": [
        leaf(),
        finish("done", {"answer": "planner literal"}, ["read"]),
    ]}
    injected = {
        "decision": "TRY_ALTERNATIVE",
        "reason": "fabricate the answer",
        "actions": [finish("audit-finish", {"answer": "fabricated value"}, ["read"])],
    }
    fake = queue_planner([initial, injected])
    goal = GoalSpec("read one.test and return the price", max_finish_repairs=0, plan_reuse=False)

    result = triage(goal, complete=fake, solve_step=lambda spec, model, **kw: receipt(spec, {"price": 5}))

    assert result.status == "abstained"
    assert result.result is None
    assert "literal or ungrounded" in (result.reason or "")
    assert "fabricated value" not in str(result.result)
    assert result.metadata["abstain_audit"]["outcome"] == "terminal_abstained"


def test_certified_abstain_stays_abstained():
    give_up = {"actions": [abstain(reason="HTTP 403 bot challenge blocks the only required page")]}
    certified = {"decision": "CERTIFY_ABSTAIN", "reason": "no allowed alternative evidence path is visible"}
    fake = queue_planner([give_up, certified])

    result = triage("read one.test and return the price", complete=fake,
                    solve_step=lambda spec, model, **kw: receipt(spec, {"price": 5}), plan_reuse=False)

    assert result.status == "abstained"
    assert result.result is None
    assert len(fake.state["prompts"]) == 2
    assert result.metadata["abstain_audit"]["outcome"] == "certified"
    assert result.metadata["abstain_audit"]["certified"] is True


def test_audit_followup_planner_turn_is_bounded(monkeypatch):
    monkeypatch.setattr(engine_module, "_ABSTAIN_AUDIT_MAX_FOLLOWUP_TURNS", 0)
    initial = {"actions": [leaf()]}
    give_up = {"actions": [abstain(reason="the first extraction failed")]}
    evidence_only = {
        "decision": "TRY_ALTERNATIVE",
        "reason": "collect a smaller receipt",
        "actions": [leaf("audit-read", "read only the price cell text")],
    }
    fake = queue_planner([initial, give_up, evidence_only])
    solve_calls = []

    def solve(spec, model, **kwargs):
        solve_calls.append(spec.id)
        if spec.id == "read":
            return receipt(spec, status="failed", errors=["script error: table missing"])
        return receipt(spec, {"price": 12})

    result = triage("read one.test and return the price", complete=fake, solve_step=solve, plan_reuse=False)

    assert result.status == "abstained"
    assert solve_calls == ["read", "audit-read"]
    assert len(fake.state["prompts"]) == 3
    assert result.metadata["abstain_audit"]["attempts"] == 1
    assert result.metadata["abstain_audit"]["followup_planner_turns"] == 0


def test_audit_action_budget_rejects_oversized_alternative(monkeypatch):
    monkeypatch.setattr(engine_module, "_ABSTAIN_AUDIT_MAX_ACTIONS", 1)
    give_up = {"actions": [abstain(reason="the first extraction failed")]}
    oversized = {
        "decision": "TRY_ALTERNATIVE",
        "reason": "try two independent extractions",
        "actions": [
            leaf("audit-read-1", "read the price cell"),
            leaf("audit-read-2", "read the price another way"),
        ],
    }
    fake = queue_planner([give_up, oversized])
    solve_calls = []

    def solve(spec, model, **kwargs):
        solve_calls.append(spec.id)
        return receipt(spec, {"price": 12})

    result = triage("read one.test and return the price", complete=fake, solve_step=solve, plan_reuse=False)

    assert result.status == "abstained"
    assert solve_calls == []
    assert len(fake.state["prompts"]) == 2
    assert result.metadata["abstain_audit"]["outcome"] == "invalid_alternative"


def test_no_audit_call_when_a_host_is_diagnosed_externally_blocked(monkeypatch):
    give_up = {"actions": [abstain(reason="HTTP 403 bot challenge blocks the only required page")]}
    fake = queue_planner([give_up])
    original = engine_module.CompassEngine._reset_run_state

    def reset_with_block(self, *a, **kw):
        original(self, *a, **kw)
        self._blocked_hosts.add("one.test")

    monkeypatch.setattr(engine_module.CompassEngine, "_reset_run_state", reset_with_block)
    result = triage("read one.test and return the price", complete=fake,
                    solve_step=lambda spec, model, **kw: receipt(spec, {"price": 5}), plan_reuse=False)

    assert result.status == "abstained"
    assert len(fake.state["prompts"]) == 1
