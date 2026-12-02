"""Offline tests for planner-facing callable Atlas actions."""

import copy
import json
from pathlib import Path

import pytest

from atlas import auth, store
from atlas.contract import ExecutionReceipt
from atlas.compass import actions_api
from atlas.compass.engine import triage
from atlas.compass.site_registry import SiteRegistry


@pytest.fixture
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setenv("ATLAS_PLAN_CACHE_DIR", str(tmp_path / "plans"))
    return tmp_path


def receipt(spec, output="answer", *, tier=None, calls=0.0, ok=True):
    return ExecutionReceipt(
        task_id=spec.id, site=(spec.site or "") + ("#" + spec.auth_state if getattr(spec, "auth_state", None) and getattr(spec, "auth_state", None) != "anon" else ""), task_kind=spec.task_kind,
        effect_class=spec.effect_class, status="ok" if ok else "failed", verified=ok,
        output=output if ok else None, output_type="str" if ok else "none",
        final_url=spec.start_url, final_text=str(output or ""), reuse_tier=tier,
        llm_calls=calls, errors=[] if ok else ["boom"],
        evidence={"requests": [{"method": "GET", "url": spec.start_url or "http://new.test/"}]},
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


def seed_shape(tmp_path, host="one.test", item="chair"):
    version = store.save(host, {"host": host, "base_url": f"http://{host}/", "templates": [], "connectors": [], "pages": []}, None, [], 0.0, status="candidate")
    store.activate(host, version, reason="test")
    script = tmp_path / "shape_script.py"
    script.write_text("def run(page, params):\n    return params\n", encoding="utf-8")
    shape_text = "read the price for {item}"
    example = f"read the price for {item}"
    contract = {"task_kind": "extract_value", "effect_class": "read_only", "start_url": f"http://{host}/{item}"}
    key = store.save_shape(host, shape_text, None, {"item": item}, str(script), {"kind": "str"}, example,
                           step_contract=contract)
    assert key
    store.index_task(host, example, key, {"item": item}, {"kind": "str", "_start_url": f"http://{host}/{item}"})
    return key, actions_api.action_id_for(host, key)


def call_plan(action_id, params, step_id="call"):
    return {"actions": [
        {"type": "call_action", "id": step_id, "action_id": action_id, "params": params},
        {"type": "finish", "id": "done", "result": {"answer": f"@{step_id}.output"}, "depends_on": [step_id], "sources": [step_id]},
    ]}


def test_signatures_are_built_from_store_shapes_and_inspect_site_shows_them(isolated_store, tmp_path):
    key, action_id = seed_shape(tmp_path)
    signatures = actions_api.action_signatures("one.test")
    assert len(signatures) == 1
    sig = signatures[0]
    assert sig["action_id"] == action_id
    assert sig["param_names"] == ["item"]
    assert sig["example_params"] == {"item": "chair"}
    assert sig["output"]["type"] == "string"
    assert sig["track_record"]["uses"] == 0

    report = SiteRegistry().inspect_site("one.test", refresh=True)
    assert report.action_signatures[0]["action_id"] == action_id
    assert action_id in report.prompt_summary()
    assert "params[item]" in report.prompt_summary()


def test_call_action_donor_params_exact_hit_and_zero_leaf_model_calls(isolated_store, tmp_path):
    _key, action_id = seed_shape(tmp_path)
    seen = []

    def solve(spec, model, **kw):
        seen.append((spec.task, kw.get("shape_id")))
        return receipt(spec, "12", tier="exact", calls=0.0)

    result = triage("get the chair price", complete=planner([call_plan(action_id, {"item": "chair"})]), solve_step=solve)
    assert result.status == "completed"
    assert result.result == {"answer": "12"}
    assert seen == [("read the price for chair", seen[0][1])]
    assert seen[0][1]
    assert result.leaf_llm_calls == 0
    assert result.receipts[0]["reuse_tier"] == "action_exact"


def test_call_action_new_params_uses_forced_shape_path(isolated_store, tmp_path):
    key, action_id = seed_shape(tmp_path)
    seen = []

    def solve(spec, model, **kw):
        seen.append((spec.task, spec.start_url, kw.get("shape_id"), kw.get("reuse"), getattr(spec, "forced_params", None)))
        return receipt(spec, "30 for table", tier="shape", calls=1.0)

    result = triage("get the table price", complete=planner([call_plan(action_id, {"item": "table"})]), solve_step=solve)
    assert result.status == "completed"
    assert seen == [("read the price for table", "http://one.test/table", key, True, {"item": "table"})]
    assert result.receipts[0]["reuse_tier"] == "action_shape"


def seed_url_only_shape(tmp_path, host="one.test", item="chair"):
    version = store.save(host, {"host": host, "base_url": f"http://{host}/", "templates": [], "connectors": [], "pages": []}, None, [], 0.0, status="candidate")
    store.activate(host, version, reason="test")
    script = tmp_path / "url_only_shape.py"
    script.write_text("def run(page, params):\n    return params\n", encoding="utf-8")
    contract = {"task_kind": "extract_records", "effect_class": "read_only", "start_url": f"http://{host}/search?q={item}"}
    key = store.save_shape(host, "read the search results", None, {"item": item}, str(script), {"kind": "str"},
                           "read the search results", step_contract=contract)
    assert key
    store.index_task(host, "read the search results", key, {"item": item}, {"kind": "str", "_start_url": contract["start_url"]})
    return key, actions_api.action_id_for(host, key)


def test_call_action_allows_clean_url_only_slot_and_refuses_unbound_slot(isolated_store, tmp_path):
    _key, action_id = seed_url_only_shape(tmp_path)
    seen = []

    def solve(spec, model, **kw):
        seen.append((spec.task, spec.start_url))
        return receipt(spec, "rows for table", tier="shape", calls=1.0)

    ok = triage("get table rows", complete=planner([call_plan(action_id, {"item": "table"})]), solve_step=solve)
    assert ok.status == "completed"
    assert seen == [("read the search results", "http://one.test/search?q=table")]

    # A slot with neither a task span nor a URL span still fails closed.
    script = tmp_path / "unbound_shape.py"
    script.write_text("def run(page, params):\n    return params\n", encoding="utf-8")
    contract = {"task_kind": "extract_records", "effect_class": "read_only", "start_url": "http://one.test/search"}
    bad_key = store.save_shape("one.test", "read the page", None, {"item": "chair"}, str(script), {"kind": "str"},
                               "read the page", step_contract=contract)
    store.index_task("one.test", "read the page", bad_key, {"item": "chair"}, {"kind": "str", "_start_url": contract["start_url"]})
    bad_id = actions_api.action_id_for("one.test", bad_key)
    calls = []
    stop = {"actions": [{"type": "abstain", "id": "stop", "result": None}]}
    result = triage("get unbound table rows", complete=planner([call_plan(bad_id, {"item": "table"}), stop]),
                    solve_step=lambda spec, model, **kw: (calls.append(spec.id), receipt(spec))[1])
    assert result.status == "abstained"
    assert calls == []
    errors = " ".join(str(t.get("error")) for t in result.traces)
    assert "not parameterisable" in errors
    assert "no unambiguous substitution location in task or start_url" in errors
    assert "use the pinned donor value" in errors
    assert "'chair'" not in errors


def test_call_action_receipt_is_failed_when_changed_param_is_not_reflected(isolated_store, tmp_path):
    _key, action_id = seed_shape(tmp_path)
    stop = {"actions": [{"type": "abstain", "id": "stop", "result": None}]}

    def solve(spec, model, **kw):
        # Simulate the donor binding contamination: the task/URL were rebound, but the receipt still
        # reports the donor page and donor-only output.
        out = receipt(spec, "12 for chair", tier="shape", calls=1.0)
        out.final_url = "http://one.test/chair"
        return out

    result = triage("get the table price", complete=planner([call_plan(action_id, {"item": "table"}), stop]), solve_step=solve)
    assert result.status == "abstained"
    errors = " ".join(str(t.get("error")) for t in result.traces)
    assert "call_action param not reflected: item" in errors
    assert result.receipts[0]["ok"] is False


def test_call_action_receipt_can_reflect_changed_param_in_output(isolated_store, tmp_path):
    _key, action_id = seed_shape(tmp_path)

    def solve(spec, model, **kw):
        out = receipt(spec, "30 for table", tier="shape", calls=1.0)
        out.final_url = "http://one.test/chair"  # output evidence, rather than URL spelling, carries the reflection
        return out

    result = triage("get the table price", complete=planner([call_plan(action_id, {"item": "table"})]), solve_step=solve)
    assert result.status == "completed", result.reason
    assert result.result == {"answer": "30 for table"}


def test_unknown_action_id_is_immediate_planner_error_without_leaf(isolated_store, tmp_path):
    _key, action_id = seed_shape(tmp_path)
    calls = []
    bad = call_plan(action_id.replace(actions_api.split_action_id(action_id)[1], "missing"), {"item": "chair"})
    second = {"actions": [{"type": "abstain", "id": "stop", "result": None}]}

    def solve(spec, model, **kw):
        calls.append(spec.id)
        return receipt(spec)

    result = triage("get a price", complete=planner([bad, second]), solve_step=solve)
    assert result.status == "abstained"
    assert calls == []
    errors = " ".join(str(t.get("error")) for t in result.traces)
    assert "unknown action_id" in errors and action_id in errors


def test_write_action_cannot_bypass_scope_or_approval(isolated_store, tmp_path):
    key, action_id = seed_shape(tmp_path)
    # Rewrite the stored contract as a write. The leaf admission path must still classify and block it.
    conn = store.conn()
    conn.execute("UPDATE shapes SET step_contract_json=? WHERE site=? AND shape_key=?",
                 (json.dumps({"task_kind": "mutate", "effect_class": "external_commit", "start_url": "http://one.test/chair"}), "one.test", key))
    conn.commit()
    calls = []

    def solve(spec, model, **kw):
        calls.append(spec.id)
        return receipt(spec, tier="exact")

    result = triage("perform the requested catalog step", complete=planner([call_plan(action_id, {"item": "chair"}), {"actions": [{"type": "abstain", "id": "stop", "result": None}]}]), solve_step=solve)
    assert calls == []
    assert any(t["status"] == "blocked_policy" for t in result.traces)


class FakeRegistry:
    def __init__(self):
        self.calls = []

    def inspect_site(self, host, refresh=False):
        from atlas.compass.site_registry import SiteReport
        return SiteReport(host=host, mapped=False, base_url=f"http://{host}/")

    def ensure_map(self, host, start_url=None, stale=False):
        self.calls.append(host)
        return {"site": host, "version": 1}, {"mapped": True, "cached": True, "cost": 0.0, "error": None, "external": None}


def test_create_action_maps_writes_returns_signature_and_later_call_works(isolated_store, tmp_path):
    registry = FakeRegistry()
    created_key = []

    def solve(spec, model, **kw):
        if spec.id == "make":
            script = tmp_path / "created.py"
            script.write_text("def run(page, params):\n    return params\n", encoding="utf-8")
            contract = {"task_kind": spec.task_kind, "effect_class": spec.effect_class, "start_url": spec.start_url}
            key = store.save_shape(spec.site, "read the price for {item}", None, {"item": "chair"}, str(script),
                                   {"kind": "str"}, spec.task, step_contract=contract)
            created_key.append(key)
            store.index_task(spec.site, spec.task, key, {"item": "chair"}, {"kind": "str", "_start_url": spec.start_url})
            return receipt(spec, "created", calls=1.0)
        return receipt(spec, "12", tier="exact", calls=0.0)

    create = {"actions": [
        {"type": "create_action", "id": "make", "site": "new.test", "start_url": "http://new.test/chair",
         "task": "read the price for chair", "task_kind": "extract_value", "params": {"item": "chair"}},
        {"type": "finish", "id": "done", "result": {"answer": "@make.output"}, "depends_on": ["make"], "sources": ["make"]},
    ]}
    from atlas.compass.engine import CompassEngine
    from atlas.compass.models import GoalSpec
    engine = CompassEngine(complete=planner([create]), solve_step=solve, registry=registry)
    first = engine.run(GoalSpec("make a reusable price action"))
    assert first.status == "completed"
    assert registry.calls == ["new.test"]
    out = engine.values["make"]["output"]
    assert out == "created"
    action_meta = engine.values["make"]["action"]
    assert action_meta["action_id"].startswith("new.test:")
    assert first.receipts[0]["reuse_tier"] == "action_created"

    aid = action_meta["action_id"]
    second = triage("get chair price", complete=planner([call_plan(aid, {"item": "chair"})]), solve_step=solve)
    assert second.status == "completed"
    assert second.result == {"answer": "12"}
    assert second.receipts[0]["reuse_tier"] == "action_exact"


def test_create_action_chain_is_saved_as_call_action_and_warm_plan_hits(isolated_store, tmp_path):
    registry = FakeRegistry()

    def solve(spec, model, **kw):
        if spec.id == "make" and not getattr(spec, "forced_params", None):
            script = tmp_path / "created_for_replay.py"
            script.write_text("def run(page, params):\n    return params\n", encoding="utf-8")
            contract = {"task_kind": spec.task_kind, "effect_class": spec.effect_class, "start_url": spec.start_url}
            site_key = auth.keyed(spec.site, spec.auth_state)
            key = store.save_shape(site_key, "read the price for {item}", None, {"item": "chair"}, str(script),
                                   {"kind": "str"}, spec.task, step_contract=contract)
            store.index_task(site_key, spec.task, key, {"item": "chair"}, {"kind": "str", "_start_url": spec.start_url})
        return receipt(spec, "created", calls=0.0)

    goal = "make a reusable price action and report its answer"
    create = {"actions": [
        {"type": "create_action", "id": "make", "site": "new.test", "start_url": "http://new.test/chair",
         "task": "read the price for chair", "task_kind": "extract_value", "params": {"item": "chair"},
         "auth_state": "member"},
        {"type": "finish", "id": "done", "result": {"answer": "@make.output"}, "depends_on": ["make"], "sources": ["make"]},
    ]}
    from atlas.compass.engine import CompassEngine
    from atlas.compass.models import GoalSpec
    engine = CompassEngine(complete=planner([create]), solve_step=solve, registry=registry)
    first = engine.run(GoalSpec(goal, granted_auth_states=["member"]))
    assert first.status == "completed", first.reason
    files = list((isolated_store / "plans").glob("*.json"))
    assert len(files) == 1
    payload = json.loads(files[0].read_text(encoding="utf-8"))
    stored = next(action for action in payload["actions"] if action["id"] == "make")
    assert stored["type"] == "call_action"
    assert stored["action_id"].startswith("new.test#member:")
    assert stored["params"] == {"item": "chair"}
    assert stored["auth_state"] == "member"

    def forbidden_planner(*args, **kwargs):
        raise AssertionError("warm create-action chain must replay without planner calls")

    second = triage(goal, complete=forbidden_planner, solve_step=solve, registry=registry,
                    granted_auth_states=["member"])
    assert second.status == "completed", second.reason
    assert second.result == {"answer": "created"}
    assert second.planner_calls == 0
    assert second.metadata["plan_reuse"] == "hit"


def test_create_action_rejects_params_not_in_task_or_url(isolated_store):
    plan = {"actions": [
        {"type": "create_action", "id": "make", "site": "one.test", "start_url": "http://one.test/",
         "task": "read the price for chair", "params": {"item": "table"}},
    ]}
    result = triage("make action", complete=planner([plan, {"actions": [{"type": "abstain", "id": "stop", "result": None}]}]),
                    solve_step=lambda s, m, **kw: receipt(s))
    assert result.status == "abstained"
    assert "do not appear verbatim" in " ".join(str(t.get("error")) for t in result.traces)


def test_plan_reuse_stores_call_action_steps_and_runner_counts_action_tiers(isolated_store, tmp_path):
    _key, action_id = seed_shape(tmp_path)

    def solve(spec, model, **kw):
        return receipt(spec, "12", tier="exact", calls=0.0)

    result = triage("get the chair price", complete=planner([call_plan(action_id, {"item": "chair"})]), solve_step=solve)
    assert result.status == "completed"
    files = list((isolated_store / "plans").glob("*.json"))
    assert len(files) == 1
    payload = json.loads(files[0].read_text(encoding="utf-8"))
    kinds = [a.get("type") for a in payload["actions"]]
    assert "call_action" in kinds
    stored = next(a for a in payload["actions"] if a.get("type") == "call_action")
    assert stored["action_id"] == action_id and stored["params"] == {"item": "chair"}

    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval" / "compass"))
    import run_compass_eval as runner
    rows = [{"run_output": {"receipts": [
        {"ok": True, "status": "ok", "reuse_tier": "action_exact"},
        {"ok": True, "status": "ok", "reuse_tier": "action_shape"},
        {"ok": True, "status": "ok", "reuse_tier": "action_created"},
    ]}}]
    counts = runner.reuse_tier_counts(rows)
    assert counts["action_exact"] == counts["action_shape"] == counts["action_created"] == 1


def test_run_step_still_works(isolated_store):
    plan = {"actions": [
        {"type": "run_step", "id": "read", "task": "read answer", "site": "one.test", "start_url": "http://one.test/"},
        {"type": "finish", "id": "done", "result": {"answer": "@read.output"}, "depends_on": ["read"], "sources": ["read"]},
    ]}
    result = triage("read", complete=planner([plan]), solve_step=lambda s, m, **kw: receipt(s, "ok"))
    assert result.status == "completed" and result.result == {"answer": "ok"}


def test_leaf_identity_evidence_is_trusted_and_explicit_negative_does_not_fall_back(tmp_path):
    from atlas.contract import StepSpec
    from atlas.compass.engine import CompassEngine

    spec = StepSpec(id="leaf", task="open the detail page", site="one.test", start_url="http://one.test/detail")
    base = receipt(spec, {"heading": "different text"})
    base.final_url = "http://one.test/detail"
    base.evidence = {"identity_bound": {"item": True}}
    assert CompassEngine._param_value_reflected("chair", base, "item") is True

    negative = receipt(spec, {"heading": "chair"})
    negative.evidence = {"identity_bound": {"item": False}}
    assert CompassEngine._param_value_reflected("chair", negative, "item") is False

    fallback = receipt(spec, {"heading": "chair"})
    fallback.evidence = {}
    assert CompassEngine._param_value_reflected("chair", fallback, "item") is True


def seed_created_shape(spec, tmp_path, slots):
    script = tmp_path / ("created_" + spec.id.replace("-", "_") + ".py")
    script.write_text("def run(page, params):\n    return params\n", encoding="utf-8")
    contract = {"task_kind": spec.task_kind, "effect_class": spec.effect_class, "start_url": spec.start_url}
    key = store.save_shape(spec.site, "read PEP {pep} metadata", None, slots, str(script),
                           {"kind": "str"}, spec.task, step_contract=contract)
    store.index_task(spec.site, spec.task, key, dict(slots), {"kind": "str", "_start_url": spec.start_url})
    return key


def test_create_action_aliases_planner_param_by_value_and_later_call_binds_canonical_slot(isolated_store, tmp_path):
    registry = FakeRegistry()
    slots = {"pep": "8", "created_header": "Created", "author_header": "Author"}
    created_keys = []
    forced_seen = []

    def solve(spec, model, **kw):
        if spec.id == "make":
            created_keys.append(seed_created_shape(spec, tmp_path, slots))
            return receipt(spec, "created", calls=1.0)
        forced_seen.append(getattr(spec, "forced_params", None))
        return receipt(spec, "pep answer", tier="shape", calls=0.0)

    def complete(model, system, prompt, json_schema=None, timeout_s=180):
        if not created_keys:
            response = {"actions": [
                {"type": "create_action", "id": "make", "site": "pep.test", "start_url": "http://pep.test/8",
                 "task": "read PEP 8 metadata", "task_kind": "extract_value", "params": {"pep_number": "8"}},
            ]}
        else:
            aid = actions_api.action_id_for("pep.test", created_keys[0])
            response = {"actions": [
                {"type": "call_action", "id": "read", "action_id": aid, "params": {"pep_number": "8"},
                 "depends_on": ["make"]},
                {"type": "finish", "id": "done", "result": {"answer": "@read.output"},
                 "depends_on": ["read"], "sources": ["read"]},
            ]}
        return {"json": response, "text": "", "usd": 0.0, "latency_s": 0.0, "attempts": 1}

    from atlas.compass.engine import CompassEngine
    from atlas.compass.models import GoalSpec
    engine = CompassEngine(complete=complete, solve_step=solve, registry=registry)
    result = engine.run(GoalSpec("create and call a PEP metadata action"))
    assert result.status == "completed", result.reason
    sig = engine.values["make"]["action"]["signature"]
    assert sig["param_aliases"] == {"pep_number": "pep"}
    assert sig["param_names"] == ["pep_number"]
    assert sig["fixed_params"] == {"created_header": "Created", "author_header": "Author"}
    assert forced_seen == [{"pep": "8", "created_header": "Created", "author_header": "Author"}]
    assert result.result == {"answer": "pep answer"}


def test_create_action_ambiguous_value_mapping_stays_donor_value_only_and_records_why(isolated_store, tmp_path):
    registry = FakeRegistry()
    slots = {"pep": "8", "alternate_pep": "8", "created_header": "Created"}

    def solve(spec, model, **kw):
        seed_created_shape(spec, tmp_path, slots)
        return receipt(spec, "created", calls=1.0)

    create = {"actions": [
        {"type": "create_action", "id": "make", "site": "pep.test", "start_url": "http://pep.test/8",
         "task": "read PEP 8 metadata", "task_kind": "extract_value", "params": {"pep_number": "8"}},
        {"type": "finish", "id": "done", "result": {"answer": "@make.output"}, "depends_on": ["make"], "sources": ["make"]},
    ]}
    from atlas.compass.engine import CompassEngine
    from atlas.compass.models import GoalSpec
    engine = CompassEngine(complete=planner([create]), solve_step=solve, registry=registry)
    result = engine.run(GoalSpec("create an ambiguous PEP action"))
    assert result.status == "completed", result.reason
    sig = engine.values["make"]["action"]["signature"]
    assert sig["donor_value_only"] is True
    assert "ambiguous planner-param-to-shape-slot mapping" in sig["param_alias_error"]
    assert "param_aliases" not in sig
    assert all(not detail["parameterisable"] for detail in sig["params"].values())
    params, error = actions_api.validate_params(sig, {"pep": "9", "alternate_pep": "8", "created_header": "Created"})
    assert params is None and "not parameterisable" in error


def test_create_action_alias_mapping_is_carried_into_cached_plan_replay(isolated_store, tmp_path):
    registry = FakeRegistry()
    slots = {"pep": "8", "created_header": "Created", "author_header": "Author"}
    forced_seen = []

    def solve(spec, model, **kw):
        forced = getattr(spec, "forced_params", None)
        if not forced and not store.shapes_for(spec.site):
            seed_created_shape(spec, tmp_path, slots)
        if forced:
            forced_seen.append(dict(forced))
        return receipt(spec, "created", calls=0.0)

    goal = "make a reusable aliased PEP action and report it"
    create = {"actions": [
        {"type": "create_action", "id": "make", "site": "pep.test", "start_url": "http://pep.test/8",
         "task": "read PEP 8 metadata", "task_kind": "extract_value", "params": {"pep_number": "8"}},
        {"type": "finish", "id": "done", "result": {"answer": "@make.output"}, "depends_on": ["make"], "sources": ["make"]},
    ]}
    from atlas.compass.engine import CompassEngine
    from atlas.compass.models import GoalSpec
    engine = CompassEngine(complete=planner([create]), solve_step=solve, registry=registry)
    first = engine.run(GoalSpec(goal))
    assert first.status == "completed", first.reason
    files = list((isolated_store / "plans").glob("*.json"))
    assert len(files) == 1
    payload = json.loads(files[0].read_text(encoding="utf-8"))
    stored = next(action for action in payload["actions"] if action["type"] == "call_action")
    assert stored["params"] == {"pep_number": "8"}
    assert stored["param_aliases"] == {"pep_number": "pep"}
    assert stored["fixed_params"] == {"created_header": "Created", "author_header": "Author"}

    def forbidden_planner(*args, **kwargs):
        raise AssertionError("warm aliased create-action chain must replay without planner calls")

    forced_seen.clear()
    second = triage(goal, complete=forbidden_planner, solve_step=solve, registry=registry)
    assert second.status == "completed", second.reason
    assert second.metadata["plan_reuse"] == "hit"
    assert forced_seen == [{"pep": "8", "created_header": "Created", "author_header": "Author"}]


def test_failed_call_action_with_custom_interface_does_not_persist_or_poison_future_sessions(isolated_store, tmp_path):
    key, action_id = seed_shape(tmp_path)
    bad = {"actions": [
        {"type": "call_action", "id": "call", "action_id": action_id, "params": {},
         "param_aliases": {"thing": "item"}, "fixed_params": {"poison": "fixed"}},
    ]}
    stop = {"actions": [{"type": "abstain", "id": "stop", "result": None}]}
    calls = []

    def solve(spec, model, **kw):
        calls.append(spec.id)
        return receipt(spec)

    result = triage("get a price", complete=planner([bad, stop]), solve_step=solve)
    assert result.status == "abstained"
    assert calls == []
    assert store.get_action_interface("one.test", key, "") is None
    rebuilt = actions_api.action_signatures("one.test")[0]
    assert rebuilt["param_names"] == ["item"]
    assert "param_aliases" not in rebuilt
    assert rebuilt["fixed_params"] == {}


def test_apply_param_aliases_is_pure_idempotent_and_keeps_canonical_substitution(isolated_store, tmp_path):
    key, _action_id = seed_shape(tmp_path)
    base = actions_api.action_signatures("one.test")[0]
    first = actions_api.apply_param_aliases(base, {"thing": "item"}, {})
    second = actions_api.apply_param_aliases(first, {"thing": "item"}, {})

    assert store.get_action_interface("one.test", key, "") is None
    assert second["shape_example_params"] == {"item": "chair"}
    assert second["canonical_example_params"] == {"item": "chair"}
    assert second["example_params"] == {"thing": "chair"}
    params, error = actions_api.validate_params(second, {"thing": "table"})
    assert error is None and params == {"item": "table"}
    task, error = actions_api.render_task_text(
        second["example_task"], second["shape_example_params"], params, second["slot_locations"])
    assert error is None and task == "read the price for table"
    url, error = actions_api.render_start_url_checked(
        second["start_url_template"], second["shape_example_params"], params, second["slot_locations"])
    assert error is None and url == "http://one.test/table"


def test_shape_template_fallback_requires_a_unique_whole_token_occurrence():
    locations = actions_api.build_slot_locations(
        "Open invoice 1 total", "http://one.test/invoices/1", {"invoice": "1"},
        "Open invoice {invoice} for Q1")
    assert locations["invoice"]["parameterisable"] is True
    rendered, error = actions_api.render_task_text(
        "Open invoice 1 total", {"invoice": "1"}, {"invoice": "2"}, locations)
    assert error is None and rendered == "Open invoice 2 total"

    embedded = actions_api.build_slot_locations(
        "Open invoice 2021 total", "http://one.test/invoices/1", {"invoice": "1"},
        "Open invoice {invoice} for Q1")
    rendered, error = actions_api.render_task_text(
        "Open invoice 2021 total", {"invoice": "1"}, {"invoice": "2"}, embedded)
    assert rendered is None
    assert "no exact declared substitution span" in error

    embedded_word = actions_api.build_slot_locations(
        "Open the category page", "http://one.test/cat", {"item": "cat"},
        "Open the {item} page")
    rendered, error = actions_api.render_task_text(
        "Open the category page", {"item": "cat"}, {"item": "dog"}, embedded_word)
    assert rendered is None
    assert "no exact declared substitution span" in error


def test_url_only_slot_fails_closed_when_casefolded_donor_remains_in_task_text():
    locations = actions_api.build_slot_locations(
        "Read Chair search results", "http://one.test/search?q=chair", {"item": "chair"},
        "read search results")
    assert locations["item"]["task"] is None
    assert locations["item"]["task_occurs"] is True
    task, task_error = actions_api.render_task_text(
        "Read Chair search results", {"item": "chair"}, {"item": "table"}, locations)
    assert task is None
    assert "no exact declared substitution span" in task_error
    url, url_error = actions_api.render_start_url_checked(
        "http://one.test/search?q=chair", {"item": "chair"}, {"item": "table"}, locations)
    assert url_error is None and url == "http://one.test/search?q=table"
    error = actions_api.validate_rendered_substitutions(
        {"item": "chair"}, {"item": "table"}, locations, "Read Chair search results", url)
    assert error is not None and "cannot be bound safely" in error
    legacy = {"item": {key: value for key, value in locations["item"].items() if key != "task_occurs"}}
    error = actions_api.validate_rendered_substitutions(
        {"item": "chair"}, {"item": "table"}, legacy, "Read Chair search results", url)
    assert error is not None and "cannot be bound safely" in error


def test_planner_hint_contains_only_parameter_names_and_types(isolated_store, tmp_path):
    seed_shape(tmp_path)
    signature = actions_api.action_signatures("one.test")[0]
    signature["fixed_params"] = {"token": "secret-fixed-value"}
    _params, error = actions_api.validate_params(signature, {})
    assert error is not None
    assert "item (str)" in error
    assert "token (str)" in error
    assert "chair" not in error
    assert "secret-fixed-value" not in error
    assert "call_example" not in error


def test_public_sync_eligibility_uses_verified_binding_metadata(isolated_store, tmp_path, monkeypatch):
    seed_shape(tmp_path)
    shape = store.shapes_for("one.test")[0]
    seen = {}

    def candidate(site, **kwargs):
        seen["site"] = site
        seen.update(kwargs)
        return True

    monkeypatch.setattr(store, "is_public_sync_candidate", candidate)
    sig = actions_api.signature_from_shape("one.test", shape, bindings=store.shape_bindings("one.test"))
    assert seen == {
        "site": "one.test",
        "effect_class": "read_only",
        "auth_state": "anon",
        "code_sha": shape["shape_code_sha"],
        "verified": True,
        "private": False,
    }
    assert sig["public_sync_eligible"] is True
    assert sig["public_action_fingerprint"] == sig["public_fingerprint"]

    def no_public_row(site, shape_row):
        row = actions_api.signature_from_shape(site, shape_row, bindings=store.shape_bindings("one.test"))
        assert "public_fingerprint" not in row
        assert "public_action_fingerprint" not in row
        assert "public_sync_eligible" not in row

    no_public_row("one.test#member", shape)
    write_shape = copy.deepcopy(shape)
    write_shape["step_contract"] = {**write_shape["step_contract"], "effect_class": "session_write"}
    no_public_row("one.test", write_shape)
    hashless = copy.deepcopy(shape)
    hashless.pop("shape_code_sha", None)
    no_public_row("one.test", hashless)
    unverified = copy.deepcopy(shape)
    unverified.pop("verified_at", None)
    unverified_row = actions_api.signature_from_shape("one.test", unverified, bindings=[])
    assert "public_fingerprint" not in unverified_row
    assert "public_action_fingerprint" not in unverified_row
    assert "public_sync_eligible" not in unverified_row
    private = copy.deepcopy(shape)
    private["private"] = True
    no_public_row("one.test", private)
