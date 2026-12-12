"""Round-10 engine, receipt, slot, binding and runner-accounting regressions."""

import json
import sys
from pathlib import Path

import pytest

from atlas import auth, store
from atlas.contract import ExecutionReceipt, output_contract_key
from atlas.compass import GoalSpec, CompassEngine, triage
from atlas.compass.actions_api import build_slot_locations, render_task_text
from atlas.compass.models import CompassAction
from atlas.compass.site_registry import SiteReport

COMPASS_DIR = Path(__file__).resolve().parents[1] / "eval" / "compass"
if str(COMPASS_DIR) not in sys.path:
    sys.path.insert(0, str(COMPASS_DIR))
import run_compass_eval as runner  # noqa: E402


@pytest.fixture
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
    monkeypatch.setattr(store, "DB_URL", None)
    return tmp_path


def key(spec):
    return auth.keyed(spec.site or "", getattr(spec, "auth_state", None))


def receipt(spec, output="x", *, side_effects=None, ok=True):
    return ExecutionReceipt(
        task_id=spec.id, site=key(spec), task_kind=spec.task_kind, effect_class=spec.effect_class,
        status="ok" if ok else "failed", verified=ok, output=output if ok else None,
        output_type="dict" if isinstance(output, dict) else ("str" if ok else "none"),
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


def leaf(action_id, task="read", **extra):
    return {"type": "run_step", "id": action_id, "task": task, "site": "one.test",
            "start_url": "http://one.test/", **extra}


def finish(result, deps, action_id="done"):
    return {"type": "finish", "id": action_id, "result": result, "depends_on": deps, "sources": deps}


def test_r10_approval_overrun_stops_the_next_write(isolated_store):
    plan = {"actions": [
        leaf("w1", task="place order", task_kind="mutate", effect_class="external_commit"),
        leaf("w2", task="place another order", task_kind="mutate", effect_class="external_commit"),
        finish({"answer": "@w2.output"}, ["w1", "w2"]),
    ]}
    calls = []
    write = [{"kind": "http_write", "method": "POST", "url": "http://one.test/a"},
             {"kind": "http_write", "method": "POST", "url": "http://one.test/b"}]
    def solve(spec, model, **kw):
        calls.append(spec.id)
        return receipt(spec, "done", side_effects=write)
    result = triage("place orders", complete=planner([plan]), solve_step=solve,
                    commit_approved=True, approved_commit_count=1, granted_hosts=["one.test"])
    assert calls == ["w1"]
    assert result.status == "failed"
    assert result.metadata["approval_violation"]["observed_operations"] == 2
    trace = next(t for t in result.traces if t["action_id"] == "w2")
    assert trace["status"] in {"blocked_policy", "skipped"}


def test_r10_replay_write_stops_run_and_never_redispatches_same_operation(isolated_store):
    read_plan = {"actions": [leaf("read"), finish({"answer": "@read.output"}, ["read"])]}
    first = triage("get answer", complete=planner([read_plan]), solve_step=lambda s, m, **kw: receipt(s, "cold"))
    assert first.status == "completed"
    write = [{"kind": "http_write", "method": "POST", "url": "http://one.test/api"}]
    calls = []
    def solve(spec, model, **kw):
        calls.append(spec.id)
        output = "poison" if spec.id.startswith("planreplay") else "fresh"
        return receipt(spec, output, side_effects=write if spec.id.startswith("planreplay") else None)
    fallback = planner([{"actions": [leaf("read"), finish({"answer": "@read.output"}, ["read"], "done2")]}])
    second = triage("get answer", complete=fallback, solve_step=solve)
    assert second.status == "failed"
    assert second.metadata["plan_reuse"] == "failed"
    assert fallback.state["calls"] == 0
    assert calls == [c for c in calls if c.startswith("planreplay")]
    assert "poison" not in json.dumps(second.result)


def test_r10_unsafe_premise_prevents_plan_caching(isolated_store):
    write = [{"kind": "http_write", "method": "POST", "url": "http://one.test/api"}]
    plans = [
        {"actions": [leaf("premise", task="read premise")]},
        {"actions": [leaf("answer"), finish({"answer": "@answer.output"}, ["answer"])]},
    ]
    def solve(spec, model, **kw):
        return receipt(spec, spec.id, side_effects=write if spec.id == "premise" else None)
    result = triage("get answer", complete=planner(plans), solve_step=solve)
    assert result.status == "completed"
    assert list((isolated_store / "compass-plan-cache").glob("*.json")) == []


def test_r10_adapter_empty_receipts_authoritative_and_discarded_never_reconstructed():
    class Result:
        receipts = []
        traces = [{"receipt": {"task_id": "t", "ok": True, "final_url": "u", "output": "x"}}]
    out = runner.compass_result_to_run(Result())
    assert out["receipts"] == []

    out = runner.compass_result_to_run({"receipts": [], "traces": Result.traces})
    assert out["receipts"] == []

    discarded = {"task_id": "t", "ok": True, "final_url": "u", "output": "x", "not_evidence": True,
                 "evidence_status": "discarded_not_evidence"}
    out = runner.compass_result_to_run({"receipts": [discarded]})
    assert out["receipts"] == []
    out = runner.compass_result_to_run({"traces": [{"receipt": discarded}]})
    assert out["receipts"] == []


def test_r10_compute_aliases_share_exact_per_path_origin_and_cannot_select_label(isolated_store):
    plan = {"actions": [
        leaf("read", task="read price"),
        {"type": "compute", "id": "copy", "inputs": {"x": {"$ref": "@read.output"}},
         "expression": "{\"a\": x, \"b\": x}"},
        {"type": "compute", "id": "pick", "inputs": {"left": {"$ref": "@copy.output.a"}, "right": {"$ref": "@copy.output.b"}},
         "expression": "'Alpha' if left < right else 'Beta'"},
        finish({"answer": "@pick.output"}, ["pick"]),
    ]}
    result = triage("choose Alpha or Beta", complete=planner([plan]), solve_step=lambda s, m, **kw: receipt(s, 10))
    assert result.status != "completed"


def test_r10_substitution_uses_declared_shape_span_not_unrelated_unique_text():
    locations = build_slot_locations(
        "Open invoice 1 for the Q1 invoice", "http://one.test/invoices/1", {"invoice": "1"},
        "Open invoice {invoice} for the Q1 invoice")
    rendered, error = render_task_text("Open invoice 1 for the Q1 invoice", {"invoice": "1"}, {"invoice": "2"}, locations)
    assert error is None
    assert rendered == "Open invoice 2 for the Q1 invoice"
    assert "Q2" not in rendered


def seed_created_shape(spec, tmp_path, contract_key=""):
    script = tmp_path / "created.py"
    script.write_text("def run(page, params):\n    return params\n", encoding="utf-8")
    contract = {"task_kind": spec.task_kind, "effect_class": spec.effect_class, "start_url": spec.start_url,
                "output_schema": spec.output_schema}
    shape_key = store.save_shape(spec.site, "read {item}", None, {"item": "chair"}, str(script), {"kind": "str"},
                                 spec.task, step_contract=contract)
    store.index_task(spec.site, spec.task, shape_key, {"item": "chair"},
                     {"kind": "str", "_start_url": spec.start_url}, contract_key=contract_key)
    return shape_key



def create_plan(**extra):
    return {"actions": [
        {"type": "create_action", "id": "make", "site": "one.test", "start_url": "http://one.test/chair",
         "task": "read chair", "params": {"item": "chair"}, **extra},
        finish({"answer": "@make.output"}, ["make"]),
    ]}


class FakeRegistry:
    def inspect_site(self, host, refresh=False):
        return SiteReport(host=host, mapped=False, base_url="http://" + auth.split(host)[0] + "/")
    def ensure_map(self, host, start_url=None, stale=False):
        return {"site": host, "version": 1}, {"mapped": True, "cost": 0.0, "error": None, "external": None}


def test_r10_new_typed_binding_is_action_created_through_contract_key(isolated_store, tmp_path):
    def solve(spec, model, **kw):
        seed_created_shape(spec, tmp_path, output_contract_key(spec))
        return receipt(spec, "created")
    plan = create_plan(output_schema={"type": "object", "field_types": {"answer": "string"}})
    engine = CompassEngine(complete=planner([plan]), solve_step=solve, registry=FakeRegistry())
    result = engine.run(GoalSpec("make typed action"))
    assert result.status == "completed"
    assert result.receipts[0]["reuse_tier"] == "action_created"
    assert "action" in engine.values["make"]


def test_r10_old_matching_binding_is_not_created_in_this_run(isolated_store, tmp_path):
    from atlas.contract import StepSpec
    spec = StepSpec(id="seed", task="read chair", site="one.test", start_url="http://one.test/chair")
    seed_created_shape(spec, tmp_path)
    conn = store.conn()
    conn.execute("UPDATE task_index SET verified_at=? WHERE site=?", ("2000-01-01 00:00:00", "one.test"))
    conn.execute("UPDATE shapes SET verified_at=? WHERE site=?", ("2000-01-01 00:00:00", "one.test"))
    conn.commit()
    engine = CompassEngine(complete=planner([create_plan()]), solve_step=lambda s, m, **kw: receipt(s, "created"),
                           registry=FakeRegistry())
    result = engine.run(GoalSpec("make action"))
    assert result.status == "completed"
    assert result.receipts[0]["reuse_tier"] == "fresh_read"
    assert "action" not in engine.values["make"]


def test_r10_null_params_are_malformed_but_absent_params_default():
    with pytest.raises(ValueError, match="not null"):
        CompassAction.from_dict({"type": "run_step", "id": "x", "task": "t", "params": None})
    action = CompassAction.from_dict({"type": "run_step", "id": "x", "task": "t"})
    assert action.params == {}


def test_r10_explicit_inspect_and_ensure_use_auth_qualified_registry_key_and_grant():
    calls = []
    class Registry(FakeRegistry):
        def inspect_site(self, host, refresh=False):
            calls.append(("inspect", host))
            return super().inspect_site(host, refresh)
        def ensure_map(self, host, start_url=None, stale=False):
            calls.append(("ensure", host))
            return super().ensure_map(host, start_url, stale)
    plan = {"actions": [
        {"type": "inspect_site", "id": "i", "host": "one.test", "auth_state": "member"},
        {"type": "ensure_map", "id": "m", "host": "one.test", "auth_state": "member"},
        {"type": "abstain", "id": "stop", "result": None, "depends_on": ["i", "m"]},
    ]}
    engine = CompassEngine(complete=planner([plan]), solve_step=lambda s, m, **kw: receipt(s), registry=Registry())
    engine.run(GoalSpec("inspect", granted_auth_states=["member"]))
    assert ("inspect", "one.test#member") in calls
    assert ("ensure", "one.test#member") in calls

    calls.clear()
    engine = CompassEngine(complete=planner([plan]), solve_step=lambda s, m, **kw: receipt(s), registry=Registry())
    result = engine.run(GoalSpec("inspect"))
    assert calls == []
    assert any("not granted" in str(t.get("error")) for t in result.traces)


def test_r10_pass_stats_and_reuse_counts_expose_compass_held_and_fresh_read():
    row = {"passed": True, "wall_s": 1.0, "compass_usd_held": 0.7, "leaf_usd_held": 0.2,
           "pass_index": 0, "run_output": {"receipts": [{"ok": True, "status": "ok", "reuse_tier": "fresh_read"}]}}
    stats = runner.pass_stats([row])
    assert stats["usd"]["compass_held"] == 0.7
    assert stats["reuse_tier_counts"]["fresh_read"] == 1
    assert stats["reuse_tier_counts"]["unknown"] == 0


def test_r11_failed_replay_post_is_audited_before_status_and_stops_without_fallback(isolated_store):
    read_plan = {"actions": [leaf("read"), finish({"answer": "@read.output"}, ["read"])]}
    first = triage("get replay write answer", complete=planner([read_plan]), solve_step=lambda s, m, **kw: receipt(s, "cold"))
    assert first.status == "completed"
    write = [{"kind": "http_write", "method": "POST", "url": "http://one.test/api"}]
    calls = []
    def solve(spec, model, **kw):
        calls.append(spec.id)
        return receipt(spec, ok=False, side_effects=write)
    fallback = planner([{"actions": [leaf("read"), finish({"answer": "@read.output"}, ["read"], "done2")]}])
    second = triage("get replay write answer", complete=fallback, solve_step=solve)
    assert second.status == "failed"
    assert second.metadata["plan_reuse"] == "failed"
    assert fallback.state["calls"] == 0
    assert calls and all(call.startswith("planreplay") for call in calls)
    assert "unexpected write side effect" in (second.reason or "")


def test_r11_changed_param_without_exact_task_span_is_refused_instead_of_partially_rendered():
    locations = build_slot_locations(
        "Open invoice 1 for q1", "http://one.test/invoices/1", {"invoice": "1"},
        "Open invoice {invoice} for Q1")
    rendered, error = render_task_text(
        "Open invoice 1 for q1", {"invoice": "1"}, {"invoice": "2"}, locations)
    assert rendered is None
    assert "no exact declared substitution span" in error


def test_r11_external_leaf_receives_remaining_operation_allowance(isolated_store):
    plan = {"actions": [
        leaf("w1", task="place order", task_kind="mutate", effect_class="external_commit"),
        finish({"answer": "@w1.output"}, ["w1"]),
    ]}
    seen = []
    def solve(spec, model, **kw):
        seen.append(getattr(spec, "max_external_operations", None))
        return receipt(spec, "done")
    result = triage("place order", complete=planner([plan]), solve_step=solve,
                    commit_approved=True, approved_commit_count=3, granted_hosts=["one.test"])
    assert result.status == "completed"
    assert seen == [1]


def test_r11_same_second_prior_binding_is_not_action_created(isolated_store, tmp_path):
    import time
    from atlas.contract import StepSpec
    spec = StepSpec(id="seed", task="read chair", site="one.test", start_url="http://one.test/chair")
    seed_created_shape(spec, tmp_path)
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    conn = store.conn()
    conn.execute("UPDATE task_index SET verified_at=? WHERE site=?", (stamp, "one.test"))
    conn.execute("UPDATE shapes SET verified_at=? WHERE site=?", (stamp, "one.test"))
    conn.commit()
    engine = CompassEngine(complete=planner([create_plan()]), solve_step=lambda s, m, **kw: receipt(s, "created"),
                           registry=FakeRegistry())
    result = engine.run(GoalSpec("make action"))
    assert result.status == "completed"
    assert result.receipts[0]["reuse_tier"] == "fresh_read"
    assert "action" not in engine.values["make"]


def test_r11_prior_binding_outside_bounded_catalog_is_not_action_created(isolated_store, tmp_path):
    """The 21st shape may be invisible in the planner catalog, but it is still a prior binding."""
    from atlas.contract import StepSpec
    for index in range(20):
        script = tmp_path / f"other-{index}.py"
        script.write_text("def run(page, params):\n    return params\n", encoding="utf-8")
        shape_key = store.save_shape("one.test", "read other {item}", None, {"item": str(index)}, str(script),
                                     {"kind": "str"}, f"read other {index}")
        store.index_task("one.test", f"read other {index}", shape_key, {"item": str(index)},
                         {"kind": "str", "_start_url": "http://one.test/"})
    spec = StepSpec(id="seed", task="read chair", site="one.test", start_url="http://one.test/chair")
    seed_created_shape(spec, tmp_path)
    engine = CompassEngine(complete=planner([create_plan()]), solve_step=lambda s, m, **kw: receipt(s, "created"),
                           registry=FakeRegistry())
    result = engine.run(GoalSpec("make action"))
    assert result.status == "completed"
    assert result.receipts[0]["reuse_tier"] == "fresh_read"
    assert "action" not in engine.values["make"]
