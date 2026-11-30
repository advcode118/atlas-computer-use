"""Offline regressions for the round-3 engine review findings (compute provenance, truncated audits,
grader-visible evidence, read-cache key)."""
import pytest

from atlas.contract import ExecutionReceipt
from atlas.triager import triage
from atlas.triager.models import receipt_public_dict


def receipt(spec, output=None, *, status="ok", verified=True, actions=None, errors=None, evidence=None):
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
        script_actions=list(actions or []),
        evidence=dict(evidence or {}),
        errors=list(errors or ([] if status == "ok" else ["leaf abstained"])),
    )


def planner(responses):
    state = {"i": 0}

    def complete(model, system, prompt, json_schema=None, timeout_s=180):
        idx = min(state["i"], len(responses) - 1)
        state["i"] += 1
        return {"json": responses[idx], "text": "", "usd": 0.0, "latency_s": 0.0}

    return complete


STOP = {"type": "abstain", "id": "stop", "result": {"found": False}, "reason": "done testing"}


# ---------------------------------------------------------------- compute helper provenance


def _compute_run(expression, output=None):
    plan = {"actions": [
        {"type": "run_step", "id": "read", "task": "read the prices", "site": "one.test",
         "start_url": "http://one.test/"},
        {"type": "compute", "id": "calc", "expression": expression,
         "inputs": {"p": "@read.output.price", "q": "@read.output.other", "records": "@read.output.records"}},
        {"type": "finish", "id": "done", "result": {"x": "@calc"}, "sources": ["calc"]},
    ]}
    out = output or {"price": 5, "other": 7, "records": [{"n": 1}, {"n": 2}]}
    return triage("prices", complete=planner([plan]), solve_step=lambda s, m, **k: receipt(s, out))


@pytest.mark.parametrize("expression, expected, value", [
    ("first([999, p])", "abstained", None),     # selects the planner literal
    ("first([p, 999])", "completed", 5),        # selects the grounded element
    ("max([999, p])", "abstained", None),       # the literal wins the comparison
    ("max([1, p])", "completed", 5),            # the grounded value wins the comparison
    ("min([p, q])", "completed", 5),
    ("sorted([999, p])[0]", "completed", 5),
    ("sorted([999, p])[1]", "abstained", None),
    ("[999, p][0]", "abstained", None),
    ("p * 100", "completed", 500),              # unit conversion: literal is a non-selected operand
    ("round(p / 3, 2)", "completed", 1.67),     # ndigits is a parameter
    ("len(records)", "completed", 2),
    ("sum(pluck(records, 'n'))", "completed", 3),
    ("len([999, p])", "abstained", None),       # aggregate over a planner literal
    ("sum([999, p])", "abstained", None),
    ("first([], 999)", "abstained", None),      # default literal selected
    ("first(records)['n']", "completed", 1),
])
def test_compute_helpers_ground_only_the_selected_or_fully_grounded_value(expression, expected, value):
    result = _compute_run(expression)
    assert result.status == expected, (expression, result.reason)
    if expected == "completed":
        assert result.result == {"x": value}
    else:
        assert "ungrounded" in (result.reason or "")


def test_selection_tie_between_literal_and_grounded_value_is_not_grounded():
    # 999 literal and a page value of 999: the selected element cannot be attributed to the page.
    result = _compute_run("max([999, p])", output={"price": 999, "other": 1, "records": []})
    assert result.status == "abstained"


# ---------------------------------------------------------------- truncated request audit


def test_truncated_request_audit_is_published_as_failed_and_unverified():
    spec_like = ExecutionReceipt(task_id="r", site="one.test", status="ok", verified=True, output={"v": 1},
                                 output_type="dict", evidence={"requests_truncated": True})
    public = receipt_public_dict(spec_like)
    assert public["status"] == "failed" and public["verified"] is False and public["ok"] is False
    assert any("truncated" in e for e in public["errors"])
    assert public["raw_contract"]["status"] == "failed" and public["raw_contract"]["verified"] is False

    plan = {"actions": [
        {"type": "run_step", "id": "read", "task": "read the value", "site": "one.test",
         "start_url": "http://one.test/"},
        {"type": "finish", "id": "done", "result": {"x": "@read.output"}, "depends_on": ["read"]},
    ]}
    result = triage("value", complete=planner([plan, {"actions": [STOP]}]), max_turns=2,
                    solve_step=lambda s, m, **k: receipt(s, {"v": 1}, evidence={"requests_truncated": True}))
    assert result.status != "completed"
    published = result.receipts[0]
    assert published["status"] == "failed" and published["verified"] is False
    assert any("truncated" in e for e in published["errors"])


def test_truncated_reread_never_unlocks_writes():
    first = {"actions": [
        {"type": "run_step", "id": "mut", "task": "set quantity to 2", "site": "shop.test",
         "start_url": "http://shop.test/cart", "task_kind": "mutate", "effect_class": "session_write",
         "session": "cart"},
    ]}
    second = {"actions": [
        {"type": "run_step", "id": "again", "task": "set shipping option", "site": "shop.test",
         "start_url": "http://shop.test/cart", "task_kind": "mutate", "effect_class": "session_write",
         "session": "cart"},
        STOP,
    ]}
    calls = []

    def solve(spec, model, **kwargs):
        calls.append(spec.id)
        if spec.id == "mut":
            return receipt(spec, status="failed", verified=False, errors=["write failed"])
        if "reread" in spec.id:
            return receipt(spec, {"state": "unchanged"}, evidence={"requests_truncated": True})
        return receipt(spec, {"done": True}, actions=[{"type": "fill"}])

    result = triage("change cart", complete=planner([first, second]), solve_step=solve, max_turns=3,
                    granted_hosts=["shop.test"])
    assert "again" not in calls, "a reread with a truncated audit must not unlock writes"
    reread = next(t for t in result.traces if "reread" in t["action_id"])
    assert reread["status"] == "failed"
    again = next(t for t in result.traces if t["action_id"] == "again")
    assert again["status"] == "skipped" and "write locked" in again["error"]


# ---------------------------------------------------------------- grader-visible evidence


def test_model_authored_evidence_value_and_unverified_labels_are_not_page_evidence():
    r = ExecutionReceipt(
        task_id="r", site="one.test", status="ok", verified=True, output={"v": 1}, output_type="dict",
        final_url="http://one.test/p",
        evidence={"evidence": [
            {"label": "Price", "quote": "Price: 5", "value": "MODELTOKEN", "url": "http://one.test/p",
             "label_verified": True},
            {"label": "LABELTOKEN", "quote": "Stock: 3", "value": 3, "url": "http://one.test/p",
             "label_verified": False},
        ]},
    )
    public = receipt_public_dict(r)
    blob = repr(public["evidence"]) + repr(public["verifier_quote"]) + repr(public["raw_contract"]["evidence"])
    assert "MODELTOKEN" not in blob
    assert "LABELTOKEN" not in blob
    assert "Price: 5" in public["verifier_quote"] and "Stock: 3" in public["verifier_quote"]
    entries = public["evidence"]["evidence"]
    assert entries[0] == {"quote": "Price: 5", "url": "http://one.test/p", "label": "Price", "label_verified": True}
    assert entries[1] == {"quote": "Stock: 3", "url": "http://one.test/p"}


# ---------------------------------------------------------------- read-cache key


def test_read_cache_key_keeps_inner_whitespace():
    def run(first_task, second_task):
        calls = []
        plan1 = {"actions": [{"type": "run_step", "id": "a", "task": first_task, "site": "one.test",
                              "start_url": "http://one.test/"}]}
        plan2 = {"actions": [{"type": "run_step", "id": "b", "task": second_task, "site": "one.test",
                              "start_url": "http://one.test/"}, STOP]}
        triage("read", complete=planner([plan1, plan2]), max_turns=3,
               solve_step=lambda s, m, **k: calls.append(s.id) or receipt(s, {"v": 1}))
        return calls

    assert run("find 'a  b'", "find 'a b'") == ["a", "b"]
    assert run("  find 'a b'\n", "find 'a b'") == ["a"]
