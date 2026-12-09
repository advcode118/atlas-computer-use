"""Offline regressions for round-5 engine findings."""
import pytest

from atlas import providers
from atlas.contract import ExecutionReceipt, StepSpec
from atlas.compass import triage
from atlas.compass.engine import CompassEngine
from atlas.compass.safety import Budgets, BudgetTracker


def receipt(spec, output=None, *, status="ok", verified=True, errors=None, evidence=None):
    return ExecutionReceipt(
        task_id=spec.id,
        site=(spec.site or "") + ("#" + spec.auth_state if getattr(spec, "auth_state", None) and getattr(spec, "auth_state", None) != "anon" else ""),
        task_kind=spec.task_kind,
        effect_class=spec.effect_class,
        status=status,
        verified=verified,
        output=output if status == "ok" else None,
        output_type="dict" if isinstance(output, dict) else ("str" if output is not None else "none"),
        final_url=spec.start_url,
        final_text=str(output) if output is not None else "",
        session_id=spec.session_id,
        evidence=dict(evidence or {}),
        errors=list(errors or ([] if status == "ok" else ["leaf failed"])),
    )


def planner(responses):
    state = {"i": 0}

    def complete(model, system, prompt, json_schema=None, timeout_s=180):
        idx = min(state["i"], len(responses) - 1)
        state["i"] += 1
        return {"json": responses[idx], "text": "", "usd": 0.0, "latency_s": 0.0}

    return complete


STOP = {"type": "abstain", "id": "stop", "result": {"found": False}, "reason": "done testing"}


def test_mutation_reread_exception_marks_receipt_and_run_audit_incomplete():
    first = {"actions": [
        {"type": "run_step", "id": "mut", "task": "set quantity to 2", "site": "shop.test",
         "start_url": "http://shop.test/cart", "task_kind": "mutate", "effect_class": "session_write",
         "session": "cart"},
    ]}

    def solve(spec, model, **kwargs):
        if spec.id == "mut":
            return receipt(spec, status="failed", verified=False, errors=["write failed"])
        if "reread" in spec.id:
            raise RuntimeError("reread transport exploded")
        return receipt(spec, {"ok": True})

    result = triage("change cart", complete=planner([first, {"actions": [STOP]}]), solve_step=solve,
                    max_turns=2, granted_hosts=["shop.test"])
    assert len(result.receipts) == 2
    reread = result.receipts[-1]
    assert "reread" in reread["task_id"] and reread["audit_incomplete"] is True
    assert reread["raw_contract"]["evidence"].get("requests_lost") is not False
    assert result.audit_incomplete is True and result.metadata["audit_incomplete"] is True


def test_planner_success_counts_retry_attempts_and_tracks_held_spend_separately():
    response = providers.LLMResponse(
        text="", json={"actions": [STOP]}, provider="openai", billing_mode="api", model="gpt-6.1-sol",
        latency_s=0.1, usd=0.01, tokens=None, attempts=2, usd_held=0.04,
    )
    result = triage("answer", complete=lambda *a, **k: response, solve_step=lambda s, m, **k: receipt(s, {}),
                    max_abstain_audits=0)
    assert result.planner_calls == 2
    assert result.planner_usd == pytest.approx(0.01)
    assert result.planner_usd_held == pytest.approx(0.04)
    assert result.usd == pytest.approx(0.01)  # held reservations are possible spend, not settled spend
    assert result.to_dict()["planner_usd_held"] == pytest.approx(0.04)
    assert result.to_run_output()["planner_usd_held"] == pytest.approx(0.04)
    assert result.provider_responses[0]["attempts"] == 2
    assert result.provider_responses[0]["usd_held"] == pytest.approx(0.04)


def test_leaf_deadline_is_a_live_callable_refreshed_by_run_credit():
    seen = {}

    def solve(spec, model, deadline=None):
        seen["deadline"] = deadline
        seen["first"] = deadline() if callable(deadline) else None
        return receipt(spec, {"ok": True})

    engine = CompassEngine(complete=lambda *a, **k: None, solve_step=solve)
    tracker = BudgetTracker(Budgets(max_time_s=20, hard_max_time_s=60))
    engine._budget_tracker = tracker
    spec = StepSpec(task="read", site="one.test", start_url="http://one.test/", id="read")
    engine._call_leaf(spec)

    assert callable(seen["deadline"]) and not isinstance(seen["deadline"], float)
    tracker.extend_deadline(7)
    assert seen["deadline"]() == pytest.approx(seen["first"] + 7)


def _compute_run(expression, output=None):
    plan = {"actions": [
        {"type": "run_step", "id": "read", "task": "read the records", "site": "one.test",
         "start_url": "http://one.test/"},
        {"type": "compute", "id": "calc", "expression": expression,
         "inputs": {"records": "@read.output.records"}},
        {"type": "finish", "id": "done", "result": {"x": "@calc"}, "sources": ["calc"]},
    ]}
    out = output or {"records": [{"n": 1}, {"n": 2}]}
    return triage("records", complete=planner([plan]), solve_step=lambda s, m, **k: receipt(s, out))


@pytest.mark.parametrize("expression, expected, value", [
    ('sum(pluck(records, "n"))', "completed", 3),
    ('sum(pluck(where(records, "n", ">", 100), "n"), start=0)', "completed", 0),
    ('sum(pluck(where(records, "n", ">", 100), "n"), start=99)', "abstained", None),
    ('sum(pluck(records, "n"), start=99)', "abstained", None),
    ('sum([], start=0)', "abstained", None),
])
def test_sum_initializer_and_empty_collection_provenance(expression, expected, value):
    result = _compute_run(expression)
    assert result.status == expected, (expression, result.reason)
    if expected == "completed":
        assert result.result == {"x": value}
    else:
        assert "ungrounded" in (result.reason or "")
