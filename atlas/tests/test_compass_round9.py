"""Round-9 regressions for action evidence, replay isolation, auth keys, labels and approvals."""

import json
import time
from pathlib import Path

import pytest

from atlas import auth, store
from atlas.contract import ExecutionReceipt, StepSpec
from atlas.compass import GoalSpec, CompassEngine, triage
from atlas.compass.actions_api import build_slot_locations, render_start_url_checked, render_task_text
from atlas.compass.engine import normalize_receipt
from atlas.compass.models import CompassAction
from atlas.compass.site_registry import SiteReport


@pytest.fixture
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
    monkeypatch.setattr(store, "DB_URL", None)
    return tmp_path


def site_key(spec):
    return auth.keyed(spec.site or "", getattr(spec, "auth_state", None))


def receipt(spec, output=None, *, side_effects=None):
    ok = output is not None
    return ExecutionReceipt(
        task_id=spec.id, site=site_key(spec), task_kind=spec.task_kind, effect_class=spec.effect_class,
        status="ok" if ok else "failed", verified=ok, output=output, output_type="dict" if isinstance(output, dict) else ("str" if ok else "none"),
        final_url=spec.start_url, final_text=str(output or ""), session_id=spec.session_id,
        side_effects=list(side_effects or []), errors=[] if ok else ["boom"],
        evidence={"requests": [{"method": "GET", "url": spec.start_url or "http://one.test/"}]},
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


def leaf(action_id, task="read", output=None, **extra):
    return {"type": "run_step", "id": action_id, "task": task, "site": "one.test",
            "start_url": "http://one.test/", **extra}


def finish(action_id, result, deps):
    return {"type": "finish", "id": "done", "result": result, "depends_on": deps, "sources": deps}


class FakeRegistry:
    def __init__(self):
        self.inspected = []
        self.ensured = []
    def inspect_site(self, host, refresh=False):
        self.inspected.append(host)
        return SiteReport(host=host, mapped=False, base_url="http://" + auth.split(host)[0] + "/")
    def ensure_map(self, host, start_url=None, stale=False):
        self.ensured.append((host, start_url, stale))
        return {"site": host, "version": 1}, {"mapped": True, "cost": 0.0, "error": None, "external": None}


def test_n1_action_metadata_is_not_answer_evidence(isolated_store, tmp_path):
    def solve(spec, model, **kw):
        script = tmp_path / "created.py"
        script.write_text("def run(page, params):\n    return params\n", encoding="utf-8")
        contract = {"task_kind": spec.task_kind, "effect_class": spec.effect_class, "start_url": spec.start_url}
        key = store.save_shape(spec.site, "read {item}", None, {"item": "chair"}, str(script), {"kind": "str"}, spec.task, step_contract=contract)
        store.index_task(spec.site, spec.task, key, {"item": "chair"}, {"kind": "str", "_start_url": spec.start_url})
        return receipt(spec, "created")
    plan = {"actions": [
        {"type": "create_action", "id": "make", "site": "one.test", "start_url": "http://one.test/chair",
         "task": "read chair", "params": {"item": "chair"}},
        finish("done", {"answer": "@make.action.signature.example_params.item"}, ["make"]),
    ]}
    engine = CompassEngine(complete=planner([plan]), solve_step=solve, registry=FakeRegistry())
    result = engine.run(GoalSpec("make action"))
    assert result.status == "abstained"
    assert "literal or ungrounded" in result.reason
    assert engine.values["make"]["output"] == "created"
    assert engine.values["make"]["action"]["signature"]["example_params"] == {"item": "chair"}


def test_n5_no_exact_persisted_binding_is_fresh_read_without_action_metadata(isolated_store):
    plan = {"actions": [
        {"type": "create_action", "id": "make", "site": "one.test", "start_url": "http://one.test/chair",
         "task": "read chair", "params": {"item": "chair"}},
        finish("done", {"answer": "@make.output"}, ["make"]),
    ]}
    engine = CompassEngine(complete=planner([plan]), solve_step=lambda s, m, **kw: receipt(s, "created"), registry=FakeRegistry())
    result = engine.run(GoalSpec("make action"))
    assert result.status == "completed"
    assert result.receipts[0]["reuse_tier"] == "fresh_read"
    assert "action" not in engine.values["make"]


def test_n4_positional_substitution_and_ambiguous_invoice_slot():
    invoice = build_slot_locations("Read invoice 1 in Q1", None, {"invoice": "1"})
    assert invoice["invoice"]["parameterisable"] is False
    rendered, error = render_task_text("Read invoice 1 in Q1", {"invoice": "1"}, {"invoice": "2"}, invoice)
    assert rendered is None and "not parameterisable" in error

    donor = {"origin": "Paris", "destination": "Rome"}
    locations = build_slot_locations("Route Paris to Rome", "http://one.test/Paris/Rome", donor)
    url, error = render_start_url_checked("http://one.test/Paris/Rome", donor,
                                          {"origin": "Rome", "destination": "Paris"}, locations)
    assert error is None
    assert url == "http://one.test/Rome/Paris"


def test_n6_action_reference_fields_imply_dependencies():
    engine = CompassEngine(complete=planner([{"actions": []}]), solve_step=lambda s, m, **kw: receipt(s, "x"))
    action = CompassAction.from_dict({"type": "call_action", "id": "call", "action_id": "@lookup.output.aid",
                                      "params": {"item": "@read.output.item"}})
    assert engine._action_dependency_ids(action.to_dict()) == {"lookup", "read"}


def test_n7_malformed_params_are_rejected_before_leaf_consumption():
    calls = []
    bad = {"actions": [{"type": "run_step", "id": "read", "task": "read", "site": "one.test",
                        "start_url": "http://one.test/", "params": ["not", "an", "object"]}]}
    result = triage("read", complete=planner([bad, {"actions": [{"type": "abstain", "id": "stop", "result": None}]}]),
                    solve_step=lambda s, m, **kw: calls.append(s.id) or receipt(s, "x"), no_progress_turns=1)
    assert result.status == "abstained"
    assert calls == []
    assert "params must be an object" in " ".join(result.errors + [str(t.get("error")) for t in result.traces])


def read_plan(action_id="read", finish_id="done"):
    return {"actions": [
        leaf(action_id),
        {"type": "finish", "id": finish_id, "result": {"answer": f"@{action_id}.output"},
         "depends_on": [action_id], "sources": [action_id]},
    ]}


def test_r1_r3_replayed_write_discards_evidence_and_fallback_cannot_see_it(isolated_store):
    first = triage("get answer", complete=planner([read_plan()]), solve_step=lambda s, m, **kw: receipt(s, "cold"))
    assert first.status == "completed"
    write = [{"kind": "http_write", "method": "POST", "url": "http://one.test/api"}]
    def replay_solve(spec, model, **kw):
        if spec.id.startswith("planreplay"):
            return receipt(spec, "discarded-replay-output", side_effects=write)
        return receipt(spec, "fresh")
    fallback = planner([read_plan(action_id="freshread", finish_id="freshdone")])
    second = triage("get answer", complete=fallback, solve_step=replay_solve)
    assert second.status == "failed"
    assert second.metadata["plan_reuse"] == "failed"
    assert fallback.state["calls"] == 0
    assert second.receipts == []
    assert len(second.discarded_receipts) == 1
    assert second.discarded_receipts[0]["not_evidence"] is True
    assert second.discarded_receipts[0]["evidence_status"] == "discarded_not_evidence"


def test_r2_premise_leaf_is_cached_and_rerun_on_replay(isolated_store):
    premise_plan = {"actions": [leaf("premise", task="read office")]}
    final_plan = {"actions": [
        leaf("chair", task="read chairs"),
        finish("done", {"answer": "@chair.output"}, ["chair"]),
    ]}
    outputs = {"premise": "office-a", "chair": "chair-a"}
    def solve(spec, model, **kw):
        return receipt(spec, outputs.get(spec.id, "fresh"))
    first = triage("chairs", complete=planner([premise_plan, final_plan]), solve_step=solve)
    assert first.status == "completed"
    cached = json.loads(next((isolated_store / "compass-plan-cache").glob("*.json")).read_text())
    assert {a["id"] for a in cached["actions"]} == {"premise", "chair"}

    outputs["premise"] = "office-b"
    fallback = planner([read_plan(action_id="fresh", finish_id="freshdone")])
    second = triage("chairs", complete=fallback, solve_step=solve)
    assert second.metadata["plan_reuse"] == "fallback"
    assert fallback.state["calls"] == 1


def test_r6_auth_qualified_inspection_and_create_action_mapping():
    registry = FakeRegistry()
    plan = {"actions": [
        {"type": "run_step", "id": "read", "task": "read", "site": "one.test", "auth_state": "member"},
        finish("done", {"answer": "@read.output"}, ["read"]),
    ]}
    result = triage("read", complete=planner([plan]), solve_step=lambda s, m, **kw: receipt(s, "x"),
                    registry=registry, granted_auth_states=["member"])
    assert result.status == "completed"
    assert "one.test#member" in registry.inspected

    registry2 = FakeRegistry()
    create = {"actions": [
        {"type": "create_action", "id": "make", "site": "one.test", "auth_state": "member",
         "start_url": "http://one.test/chair", "task": "read chair", "params": {"item": "chair"}},
        finish("done", {"answer": "@make.output"}, ["make"]),
    ]}
    triage("make", complete=planner([create]), solve_step=lambda s, m, **kw: receipt(s, "created"),
           registry=registry2, granted_auth_states=["member"])
    assert registry2.ensured and registry2.ensured[0][0] == "one.test#member"


def test_r7_adapter_receipt_identity_mismatch_is_failed():
    spec = StepSpec(task="read", site="one.test", start_url="http://one.test/", id="read",
                    task_kind="extract_value", effect_class="read_only", session_id="sess", auth_state="member")
    bad = receipt(spec, "x")
    bad.site = "one.test"
    checked = normalize_receipt(bad, spec)
    assert checked.status == "failed" and checked.output is None
    assert "site/auth key" in checked.errors[0]
    bad2 = receipt(spec, "x")
    bad2.session_id = "other"
    assert normalize_receipt(bad2, spec).status == "failed"


def test_r8_disabled_and_interrupted_plan_reuse_labels(isolated_store):
    def solve(s, m, **kw):
        return receipt(s, "answer")
    first = triage("get answer", complete=planner([read_plan()]), solve_step=solve)
    assert first.status == "completed"
    disabled = triage("get answer", complete=planner([read_plan("new", "newdone")]), solve_step=solve, plan_reuse=False)
    assert disabled.metadata["plan_reuse"] == "disabled"

    def slow_solve(spec, model, **kw):
        time.sleep(0.03)
        return receipt(spec, "fresh")
    interrupted = triage("get answer", complete=planner([read_plan("fresh", "freshdone")]), solve_step=slow_solve,
                         max_time_s=0.001)
    assert interrupted.status == "timeout"
    assert interrupted.metadata["plan_reuse"] == "interrupted"


def test_finish_over_nested_record_list_leaf_path_completes():
    nested = {
        "airport_name": "John F Kennedy International Airport",
        "runways": [{"runway": "13R/31L", "length_ft": 14511, "width_ft": 200}],
    }
    plan = {"actions": [
        leaf("read"),
        finish("done", {"answer": "@read.runways.0.length_ft"}, ["read"]),
    ]}
    result = triage("What is the first runway length?", complete=planner([plan]),
                    solve_step=lambda s, m, **kw: receipt(s, nested))
    assert result.status == "completed"
    assert result.result["answer"] == 14511


def test_compute_over_nested_record_list_leaf_path_stays_grounded():
    nested = {"runways": [{"runway": "13R/31L", "length_ft": 14511, "width_ft": 200}]}
    plan = {"actions": [
        leaf("read"),
        {"type": "compute", "id": "double", "expression": "x * 2",
         "inputs": {"x": "@read.output.runways.0.length_ft"}, "depends_on": ["read"]},
        finish("done", {"answer": "@double.output"}, ["double"]),
    ]}
    result = triage("What is twice the first runway length?", complete=planner([plan]),
                    solve_step=lambda s, m, **kw: receipt(s, nested))
    assert result.status == "completed"
    assert result.result["answer"] == 29022


def test_r9_compute_alias_origins_must_be_disjoint_and_partial_labels_fail():
    alias_plan = {"actions": [
        leaf("read"),
        {"type": "compute", "id": "alias", "expression": "x", "inputs": {"x": "@read.output.x"}, "depends_on": ["read"]},
        {"type": "compute", "id": "pick", "expression": "'Alpha' if x < y else 'Beta'",
         "inputs": {"x": "@read.output.x", "y": "@alias.output"}, "depends_on": ["read", "alias"]},
        finish("done", {"choice": "@pick.output"}, ["pick"]),
    ]}
    result = triage("Choose Alpha or Beta", complete=planner([alias_plan]),
                    solve_step=lambda s, m, **kw: receipt(s, {"x": 1}))
    assert result.status == "abstained"
    assert "literal or ungrounded" in result.reason

    partial_plan = {"actions": [
        leaf("read"),
        {"type": "compute", "id": "pick", "expression": "'Alpha' if x < y else 'Beta'",
         "inputs": {"x": "@read.output.x", "y": "@read.output.y"}, "depends_on": ["read"]},
        finish("done", {"choice": "@pick.output"}, ["pick"]),
    ]}
    partial = triage("Choose Alpha Prime or Beta Plus", complete=planner([partial_plan]),
                     solve_step=lambda s, m, **kw: receipt(s, {"x": 1, "y": 2}))
    assert partial.status == "abstained"


def test_r10_runner_model_summary_includes_leaf_held_usd():
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval" / "compass"))
    import run_compass_eval as runner
    row = {"passed": True, "wall_s": 1.0, "model_calls": 0, "compass_llm_calls": 0, "leaf_llm_calls": 0,
           "usd": 0.1, "compass_usd": 0.0, "compass_usd_held": 0.0, "leaf_usd": 0.1, "leaf_usd_held": 0.04,
           "run_output": {"receipts": []}, "pass_index": 0, "dry_run": False}
    summary = runner.summarize_rows([row], compass_model="m", leaf_model="leaf")
    assert summary["usd"]["leaf_held"] == pytest.approx(0.04)
    assert summary["passes"]["cold"]["usd"]["leaf_held"] == pytest.approx(0.04)


def commit_plan(task="send the message"):
    return {"actions": [
        leaf("send", task=task, task_kind="mutate", effect_class="external_commit"),
        finish("done", {"done": "@send.output"}, ["send"]),
    ]}


def test_r11_plural_commit_preflight_requires_enough_operations(isolated_store):
    calls = []
    result = triage("send two messages", complete=planner([commit_plan("send two messages")]),
                    solve_step=lambda s, m, **kw: calls.append(s.id) or receipt(s, "sent"),
                    commit_approved=True, approved_commit_count=1, granted_hosts=["one.test"])
    assert result.status == "approval_required"
    assert "implies 2" in result.reason
    assert calls == []


def test_r11_extra_observed_write_operations_are_approval_violation(isolated_store):
    writes = [{"kind": "http_write", "method": "POST", "url": "http://one.test/1"},
              {"kind": "http_write", "method": "POST", "url": "http://one.test/2"}]
    result = triage("send the message", complete=planner([commit_plan("send the message")]),
                    solve_step=lambda s, m, **kw: receipt(s, "sent", side_effects=writes),
                    commit_approved=True, approved_commit_count=1, granted_hosts=["one.test"])
    assert result.status == "failed"
    assert "approval violation" in result.reason
    assert result.metadata["approval_violation"]["observed_operations"] == 2
