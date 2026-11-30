import json

import pytest

from atlas.contract import ExecutionReceipt
from atlas.triager import TriagerEngine, TriagerResult, triage
from atlas.triager.models import receipt_public_dict
from atlas.triager.site_registry import SiteReport


def receipt(spec, output=None, *, status="ok", verified=True):
    return ExecutionReceipt(
        task_id=spec.id,
        site=(spec.site or "") + ("#" + spec.auth_state if getattr(spec, "auth_state", None) and getattr(spec, "auth_state", None) != "anon" else ""),
        task_kind=spec.task_kind,
        effect_class=spec.effect_class,
        status=status,
        verified=verified,
        output=output if status == "ok" else None,
        output_type="dict" if isinstance(output, dict) else "str",
        final_url=spec.start_url,
        session_id=spec.session_id,
        final_text=json.dumps(output) if output is not None else "",
    )


def planner(responses):
    state = {"i": 0, "prompts": []}

    def complete(model, system, prompt, json_schema=None, timeout_s=180):
        state["prompts"].append(prompt)
        idx = min(state["i"], len(responses) - 1)
        state["i"] += 1
        return {"json": responses[idx], "text": "", "usd": 0.0, "latency_s": 0.0}

    complete.state = state
    return complete


class FakeRegistry:
    def __init__(self):
        self.inspected = []
        self.ensured = []

    def inspect_site(self, host, refresh=False):
        self.inspected.append((host, refresh))
        return SiteReport(host=host, mapped=False, base_url=f"http://{host}/")

    def ensure_map(self, host, start_url=None, stale=False):
        self.ensured.append((host, start_url, stale))
        return {"site": host, "version": 1}, {"mapped": True, "cost": 0.0, "error": None, "external": None}


def test_reference_implies_dependency_even_when_depends_on_is_omitted():
    plan = {"actions": [
        {"type": "compute", "id": "double", "expression": "x * 2", "inputs": {"x": "@read.output"}},
        {"type": "run_step", "id": "read", "task": "read a number", "site": "one.test",
         "start_url": "http://one.test/"},
        {"type": "finish", "id": "done", "result": {"double": "@double"}, "sources": ["read", "double"]},
    ]}

    result = triage("double a web value", complete=planner([plan]), solve_step=lambda s, m, **k: receipt(s, 4))
    assert result.status == "completed"
    assert result.result == {"double": 8}
    order = [t["action_id"] for t in result.traces]
    assert order.index("read") < order.index("double") < order.index("done")


def test_inspect_and_ensure_map_actions_use_registry_and_feed_planner_context():
    first = {"actions": [{"type": "inspect_site", "id": "inspect", "host": "one.test"}]}
    second = {"actions": [{"type": "ensure_map", "id": "map", "host": "one.test",
                           "start_url": "http://one.test/start", "stale": True}]}
    third = {"actions": [{"type": "abstain", "id": "stop", "result": {"found": False}, "reason": "not found"}]}
    registry = FakeRegistry()
    complete = planner([first, second, third])
    result = triage("inspect then map", complete=complete, solve_step=lambda s, m, **k: receipt(s),
                    registry=registry, max_turns=4)
    assert result.status == "not_found"
    assert registry.inspected == [("one.test", True)]
    assert registry.ensured == [("one.test", "http://one.test/start", True)]
    assert '"mapped": false' in complete.state["prompts"][1]


def test_malformed_planner_json_is_fed_back_and_can_be_corrected():
    valid = {"actions": [{"type": "abstain", "id": "stop", "result": {"found": False}, "reason": "not found"}]}
    responses = [{"not_actions": []}, valid]
    result = triage("recover", complete=planner(responses), solve_step=lambda s, m, **k: receipt(s), max_turns=3)
    assert result.status == "not_found"
    assert result.errors and "no 'actions' list" in result.errors[0]


def test_run_output_shape_is_grader_compatible_and_json_serializable():
    plan = {"actions": [
        {"type": "run_step", "id": "read", "task": "read", "site": "one.test", "start_url": "http://one.test/"},
        {"type": "finish", "id": "done", "result": {"x": "@read.output"}, "depends_on": ["read"], "sources": ["read"]},
    ]}
    result = triage("read", complete=planner([plan]), solve_step=lambda s, m, **k: receipt(s, "x"))
    assert isinstance(result, TriagerResult)
    out = result.to_run_output()
    assert set(out) == {"status", "result", "receipts", "late_receipts", "nav_log", "network_urls", "requests",
                        "redirect_chain", "audit_incomplete", "planner_usd_held", "leaf_usd_held", "discarded_receipts"}
    assert out["status"] == "completed"
    assert out["nav_log"] == ["http://one.test/"]
    assert out["receipts"][0]["ok"] is True
    json.dumps(result.to_dict())
    json.dumps(out)


def test_receipt_public_dict_includes_grader_provenance_fields():
    class Spec:
        id = "x"
        site = "one.test"
        task_kind = "extract_value"
        effect_class = "read_only"
        start_url = "http://one.test/"
        session_id = None

    r = receipt(Spec(), "abc")
    d = receipt_public_dict(r)
    assert d["ok"] is True
    assert d["verified"] is True
    assert d["visited_urls"] == ["http://one.test/"]
    assert "page_excerpt" in d
    assert "verifier_quote" in d or "evidence" in d


def test_request_approval_terminal_and_approved_commit_path():
    ask = {"actions": [{"type": "request_approval", "id": "approval", "reason": "need approval"}]}
    result = triage("neutral workflow", complete=planner([ask]), solve_step=lambda s, m, **k: receipt(s))
    assert result.status == "approval_required"
    assert result.reason == "need approval"

    plan = {"actions": [
        {"type": "run_step", "id": "commit", "task": "submit the payment and complete the purchase",
         "site": "shop.test", "start_url": "http://shop.test/", "task_kind": "mutate",
         "effect_class": "external_commit"},
        {"type": "finish", "id": "done", "result": {"done": "@commit.output"}, "depends_on": ["commit"],
         "sources": ["commit"]},
    ]}
    specs = []

    def solve(spec, model, **kwargs):
        specs.append(spec)
        return receipt(spec, True)

    approved = triage("submit the payment and complete the purchase", complete=planner([plan]), solve_step=solve,
                      commit_approved=True, granted_hosts=["shop.test"])
    assert approved.status == "completed"
    assert specs and specs[0].approved_commit is True
    assert specs[0].effect_class == "external_commit"


def test_leaf_rejects_unsupported_provider_and_non_medium_effort():
    with pytest.raises(ValueError, match="not executable as an Atlas leaf"):
        TriagerEngine(leaf_model="devin:swe-2-1-medium", complete=lambda *a, **k: None,
                      solve_step=lambda *a, **k: None)
    with pytest.raises(ValueError, match="leaf effort"):
        TriagerEngine(leaf_model="openai:gpt-6.1-sol@high", complete=lambda *a, **k: None,
                      solve_step=lambda *a, **k: None)

