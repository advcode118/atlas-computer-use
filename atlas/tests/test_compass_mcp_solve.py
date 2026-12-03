"""Offline tests for the autonomous one-shot Compass MCP solve tool."""

import asyncio
import json
import threading
import time
from pathlib import Path

import anyio
import pytest

from atlas import store
from atlas.compass import CompassEngine
from atlas.compass.mcp_server import create_mcp_server
from atlas.compass.mcp_session import CompassMCPPolicy, CompassSessionManager
from atlas.compass.models import CompassResult, GoalSpec, receipt_public_dict
from atlas.compass.site_registry import SiteReport
from atlas.contract import ExecutionReceipt, infer_output_type


@pytest.fixture
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
    monkeypatch.setattr(store, "DB_URL", None)
    return tmp_path


class FakeRegistry:
    def inspect_site(self, host, refresh=False):
        bare = host.split("#", 1)[0]
        return SiteReport(host=host, mapped=False, base_url=f"http://{bare}/")

    def ensure_map(self, host, start_url=None, stale=False):
        return {"site": host, "version": 1}, {"mapped": True, "cost": 0.0, "error": None, "external": None}


def receipt(spec, output="answer", *, llm_calls=0.0, usd=0.0):
    return ExecutionReceipt(
        task_id=spec.id,
        site=(spec.site or "") + ("#" + spec.auth_state if spec.auth_state else ""),
        task_kind=spec.task_kind,
        effect_class=spec.effect_class,
        status="ok",
        verified=True,
        output=output,
        output_type=infer_output_type(output),
        final_url=spec.start_url,
        final_text=str(output),
        session_id=spec.session_id,
        errors=[],
        evidence={"requests": [{"method": "GET", "url": spec.start_url or "http://one.test/"}]},
        llm_calls=llm_calls,
        usd=usd,
    )


def read_actions(site="one.test"):
    return [
        {"type": "run_step", "id": "read", "task": "read answer", "site": site,
         "start_url": f"http://{site}/"},
        {"type": "finish", "id": "done", "result": {"answer": "@read.output"},
         "depends_on": ["read"], "sources": ["read"]},
    ]


def blocked_then_abstain(site="evil.test"):
    return [
        {"actions": [{"type": "run_step", "id": "read", "task": "read answer", "site": site,
                      "start_url": f"http://{site}/"}]},
        {"actions": [{"type": "abstain", "id": "stop", "result": None, "reason": "host blocked"}]},
    ]


def make_harness(output="answer", *, responses=None, planner_usd=0.01, leaf_llm_calls=0.0,
                 leaf_usd=0.0, solve_hook=None, weaken_cap=False):
    state = {
        "planner_calls": 0, "planner_models": [], "leaf_specs": [], "leaf_kwargs": [], "engines": [],
        "factory_kwargs": [], "closed_sessions": [], "fail_planner": False,
    }
    responses = list(responses or [{"actions": read_actions()}])

    def complete(model, system, prompt, json_schema=None, timeout_s=180):
        state["planner_calls"] += 1
        state["planner_models"].append(model)
        if state["fail_planner"]:
            raise AssertionError("planner must not be called on an autonomous cache hit")
        response = responses[min(state["planner_calls"] - 1, len(responses) - 1)]
        return {"json": response, "text": "", "usd": planner_usd, "latency_s": 0.0,
                "attempts": 1, "provider": "fake", "billing_mode": "test", "model": "fake"}

    def solve(spec, model, **kwargs):
        state["leaf_specs"].append(spec)
        state["leaf_kwargs"].append(dict(kwargs))
        if solve_hook is not None:
            return solve_hook(spec, model, **kwargs)
        return receipt(spec, output, llm_calls=leaf_llm_calls, usd=leaf_usd)

    def factory(leaf_model, **kwargs):
        state["factory_kwargs"].append(dict(kwargs))
        constructor_cap = None if weaken_cap else kwargs.get("operator_allowed_hosts")
        engine = CompassEngine(
            leaf_model=leaf_model,
            complete=complete,
            solve_step=solve,
            registry=FakeRegistry(),
            session_factory=lambda: "offline-session",
            close_session=lambda sid: state["closed_sessions"].append(sid),
            operator_allowed_hosts=constructor_cap,
        )
        state["engines"].append(engine)
        return engine

    return state, factory


def manager_for(factory, policy=None):
    manager = CompassSessionManager(policy or CompassMCPPolicy(), engine_factory=factory)
    return manager


def autonomous_cache_files(root):
    cache_dir = Path(root) / "compass-plan-cache"
    return sorted(cache_dir.glob("*.json")) if cache_dir.exists() else []


def interactive_cache_files(root):
    cache_dir = Path(root) / "compass-plan-cache" / "interactive_mcp"
    return sorted(cache_dir.glob("*.json")) if cache_dir.exists() else []


def test_solve_goal_terminal_shape_telemetry_policy_caps_and_no_session(isolated_store):
    state, factory = make_harness(leaf_llm_calls=2.5, leaf_usd=0.02)
    policy = CompassMCPPolicy(
        allowed_hosts=("one.test",), max_sessions=1, max_steps_ceiling=7,
        max_time_s_ceiling=20.0, max_finish_repairs_ceiling=1,
    )
    manager = manager_for(factory, policy)

    response = manager.solve_goal(
        goal="get answer", granted_hosts=["one.test"], max_steps=99, max_time_s=99.0, max_finish_repairs=9,
        metadata={"case": "offline"},
    )

    assert response["ok"] is True
    assert response["terminal"] is True
    assert response["status"] == "completed"
    assert response["result"] == {"answer": "answer"}
    assert response["reason"] is None
    assert response["error"] is None
    assert response["error_code"] is None
    assert response["result_trust"] == "untrusted_page_derived"
    assert response["untrusted_data"]["result_projection"] == "top_level_result"
    assert "verified_result" not in response["untrusted_data"]
    assert response["untrusted_data"]["receipts"]
    assert response["untrusted_data"]["traces"]
    assert "provider_responses" not in response["untrusted_data"]
    assert all("output" not in item for item in response["untrusted_data"]["receipts"])
    assert all("output" not in item and "receipt" not in item for item in response["untrusted_data"]["traces"])
    assert "untrusted_observation" not in response
    assert "result" not in response["trusted"]
    assert "receipts" not in response["trusted"]
    assert "traces" not in response["trusted"]
    assert "raw_error" not in response["trusted"]

    telemetry = response["trusted"]["telemetry"]
    for key in ("server_execution_s", "engine_latency_s", "planner_calls", "leaf_llm_calls",
                "planner_usd", "leaf_usd", "usd_total", "plan_reuse"):
        assert key in telemetry
        assert key in response
    assert telemetry["server_execution_s"] > 0
    assert telemetry["server_execution_s"] >= telemetry["engine_latency_s"] >= 0
    assert telemetry["planner_calls"] == 1
    assert telemetry["leaf_llm_calls"] == 2.5
    assert telemetry["planner_usd"] == 0.01
    assert telemetry["leaf_usd"] == 0.02
    assert telemetry["usd_total"] == 0.03
    assert telemetry["plan_reuse"] == "miss"
    assert response["plan_save"] == "saved"

    effective = response["trusted"]["policy"]
    assert effective["effective_max_steps"] == 7
    assert effective["effective_max_time_s"] == 20.0
    assert effective["effective_max_finish_repairs"] == 1
    assert effective["effective_commit_approved"] is False
    assert state["factory_kwargs"][0]["operator_allowed_hosts"] == ("one.test",)
    assert manager.session_count() == 0
    manager.close_all()


@pytest.mark.parametrize("kwargs", [
    {"goal": ""},
    {"goal": "get answer", "max_steps": 0},
    {"goal": "get answer", "max_time_s": 0.0},
    {"goal": "get answer", "commit_approved": "yes"},
    {"goal": "get answer", "plan_reuse": 1},
    {"goal": "get answer", "max_finish_repairs": -1},
    {"goal": "get answer", "metadata": []},
])
def test_solve_goal_validation_errors_are_structured_before_construction(isolated_store, kwargs):
    state, factory = make_harness()
    manager = manager_for(factory)

    response = manager.solve_goal(**kwargs)

    assert response["ok"] is False
    assert response["terminal"] is True
    assert response["status"] == "invalid_request"
    assert response["error_code"] == "invalid_request"
    assert response["result"] is None
    assert response["reason"] == response["error"]
    assert response["trusted"]["trust_domain"] == "server_control_plane"
    assert response["trusted"]["telemetry"]["server_execution_s"] >= 0
    assert response["untrusted_data"]["raw_error"] == response["error"]
    assert state["factory_kwargs"] == []
    manager.close_all()


@pytest.mark.parametrize("kwargs", [
    {"allowed_hosts": (123,)},
    {"allowed_hosts": (None,)},
    {"allowed_auth_states": (123,)},
    {"allowed_auth_states": (None,)},
])
def test_policy_rejects_non_string_scope_entries(kwargs):
    with pytest.raises(TypeError):
        CompassMCPPolicy(**kwargs)


def test_solve_goal_forces_commit_off_before_planner_or_leaf(isolated_store):
    state, factory = make_harness()
    manager = manager_for(factory)

    response = manager.solve_goal(
        goal="purchase the item on one.test", commit_approved=True, granted_hosts=["one.test"])

    assert response["status"] == "approval_required"
    assert response["error_code"] == "approval_required"
    assert response["result"] is None
    assert response["trusted"]["policy"]["caller_commit_approved"] is True
    assert response["trusted"]["policy"]["effective_commit_approved"] is False
    assert response["trusted"]["policy"]["commit_approval_forced_off"] is True
    assert state["planner_calls"] == 0
    assert state["leaf_specs"] == []
    assert response["planner_calls"] == 0
    manager.close_all()


def test_solve_goal_rejects_goal_host_outside_server_cap_before_construction(isolated_store):
    state, factory = make_harness()
    manager = manager_for(factory, CompassMCPPolicy(allowed_hosts=("one.test",)))

    response = manager.solve_goal(goal="read evil.test price")

    assert response["ok"] is False
    assert response["status"] == "policy_violation"
    assert "outside the server allowed host scope" in response["error"]
    assert response["trusted"]["telemetry"]["planner_calls"] == 0
    assert state["factory_kwargs"] == []
    manager.close_all()


def test_solve_goal_intersects_granted_hosts_and_normalizes_auth_like_start(isolated_store):
    state, factory = make_harness()
    policy = CompassMCPPolicy(allowed_hosts=("one.test",), allowed_auth_states=("member",))
    manager = manager_for(factory, policy)

    response = manager.solve_goal(
        goal="read the member answer", granted_hosts=["one.test", "evil.test"],
        granted_auth_states=["member"])

    assert response["status"] == "completed"
    effective = response["trusted"]["policy"]
    assert effective["effective_granted_hosts"] == ["one.test"]
    assert effective["dropped_granted_hosts"] == ["evil.test"]
    assert effective["effective_granted_auth_states"] == ["member"]

    before = len(state["factory_kwargs"])
    bad = manager.solve_goal(goal="read the member answer", granted_auth_states=["admin"])
    assert bad["status"] == "policy_violation"
    assert "auth state(s) not allowed" in bad["error"]
    assert len(state["factory_kwargs"]) == before
    manager.close_all()


def test_operator_cap_blocks_autonomous_leaf_before_dispatch(isolated_store):
    state, factory = make_harness(responses=blocked_then_abstain())
    manager = manager_for(factory, CompassMCPPolicy(allowed_hosts=("one.test",)))

    response = manager.solve_goal(goal="read an answer")

    assert response["status"] == "abstained"
    assert state["leaf_specs"] == []
    assert state["engines"][0]._operator_allowed_hosts == ("one.test",)
    assert state["factory_kwargs"][0]["operator_allowed_hosts"] == ("one.test",)
    manager.close_all()


def test_operator_cap_reaches_leaf_solver_kwargs(isolated_store):
    state, factory = make_harness()
    manager = manager_for(factory, CompassMCPPolicy(allowed_hosts=("one.test",)))

    response = manager.solve_goal(goal="get answer", granted_hosts=["one.test"])

    assert response["status"] == "completed"
    assert state["leaf_kwargs"]
    assert state["leaf_kwargs"][-1]["allowed_hosts"] == ("one.test",)
    manager.close_all()


def test_legacy_factory_gets_operator_cap_compatibility_shim(isolated_store):
    state, factory = make_harness(responses=blocked_then_abstain())

    def legacy_factory(leaf_model):
        return factory(leaf_model)

    manager = manager_for(legacy_factory, CompassMCPPolicy(allowed_hosts=("one.test",)))
    response = manager.solve_goal(goal="read an answer")

    assert response["status"] == "abstained"
    assert state["factory_kwargs"][0] == {}
    assert state["engines"][0]._operator_allowed_hosts == ("one.test",)
    assert state["leaf_specs"] == []
    manager.close_all()


def test_custom_factory_cannot_weaken_server_operator_cap(isolated_store):
    state, factory = make_harness(responses=blocked_then_abstain(), weaken_cap=True)
    manager = manager_for(factory, CompassMCPPolicy(allowed_hosts=("one.test",)))

    response = manager.solve_goal(goal="read an answer")

    assert response["status"] == "abstained"
    assert state["factory_kwargs"][0]["operator_allowed_hosts"] == ("one.test",)
    assert state["engines"][0]._operator_allowed_hosts == ("one.test",)
    assert state["leaf_specs"] == []
    manager.close_all()


def test_absent_grant_is_empty_hostless_scope_but_goal_named_hosts_still_work(isolated_store):
    state, factory = make_harness()
    manager = manager_for(factory)

    hostless = manager.solve_goal(goal="get answer")
    assert hostless["status"] == "abstained"
    assert state["leaf_specs"] == []
    blocked = next(t for t in hostless["untrusted_data"]["traces"] if t.get("action_id") == "read")
    assert blocked["status"] == "blocked_policy"

    named = manager.solve_goal(goal="get the answer from one.test")
    assert named["status"] == "completed"
    assert state["leaf_specs"][-1].site == "one.test"
    manager.close_all()


def test_server_owned_planner_model_is_enforced_and_caller_has_no_model_input(isolated_store):
    planner_model = "anthropic:test-planner"
    state, factory = make_harness()
    manager = manager_for(factory, CompassMCPPolicy(planner_model=planner_model))

    response = manager.solve_goal(goal="get answer", granted_hosts=["one.test"])

    assert response["status"] == "completed"
    assert state["factory_kwargs"][0]["compass_model"] == planner_model
    assert state["planner_models"] == [planner_model]
    assert state["engines"][0].compass_model == planner_model
    assert response["trusted"]["policy"]["planner_model"] == planner_model
    manager.close_all()


def test_mcp_plan_trust_domain_is_canonical_stable_and_policy_fingerprinted(isolated_store):
    _state1, factory1 = make_harness()
    _state2, factory2 = make_harness()
    base = manager_for(factory1, CompassMCPPolicy(allowed_hosts=("one.test", "two.test"), allowed_auth_states=("member",)))
    same = manager_for(factory1, CompassMCPPolicy(allowed_hosts=("two.test", "one.test"), allowed_auth_states=("member",)))
    different = manager_for(factory2, CompassMCPPolicy(allowed_hosts=("one.test",)))

    domain = base._solve_plan_trust_domain()
    assert domain.startswith("mcp_autonomous_")
    assert domain != "autonomous"
    assert len(domain) <= 64
    assert same._solve_plan_trust_domain() == domain
    assert different._solve_plan_trust_domain() != domain
    for policy in (
        CompassMCPPolicy(allowed_hosts=("two.test", "one.test"), allowed_auth_states=("member",), allow_commit_approval=True),
        CompassMCPPolicy(allowed_hosts=("two.test", "one.test"), allowed_auth_states=("member",), plan_reuse_allowed=False),
        CompassMCPPolicy(allowed_hosts=("two.test", "one.test"), allowed_auth_states=("member",), leaf_model="openai:gpt-6-luna"),
        CompassMCPPolicy(allowed_hosts=("two.test", "one.test"), allowed_auth_states=("member",), planner_model="anthropic:other-planner"),
        CompassMCPPolicy(allowed_hosts=("two.test", "one.test"), allowed_auth_states=("other",)),
    ):
        changed = manager_for(factory1, policy)
        assert changed._solve_plan_trust_domain() != domain
        changed.close_all()
    base.close_all()
    same.close_all()
    different.close_all()


def test_mcp_domain_never_reads_operator_flat_autonomous_cache(isolated_store):
    state, factory = make_harness()
    direct_engine = factory("openai:gpt-6.1-sol@medium")
    direct = direct_engine.run(GoalSpec("get answer", granted_hosts=["one.test"]))
    assert direct.status == "completed"
    assert len(autonomous_cache_files(isolated_store)) == 1
    assert state["planner_calls"] == 1

    manager = manager_for(factory)
    response = manager.solve_goal(goal="get answer", granted_hosts=["one.test"])

    assert response["status"] == "completed"
    assert response["plan_reuse"] == "miss"
    assert state["planner_calls"] == 2
    assert len(autonomous_cache_files(isolated_store)) == 1
    manager.close_all()


def test_mcp_warm_plan_reuse_uses_isolated_policy_domain(isolated_store):
    state, factory = make_harness()
    manager = manager_for(factory)

    first = manager.solve_goal(goal="get answer", granted_hosts=["one.test"])
    assert first["status"] == "completed"
    assert first["plan_reuse"] == "miss"
    assert first["plan_save"] == "saved"
    assert autonomous_cache_files(isolated_store) == []
    domain_dirs = [p for p in (isolated_store / "compass-plan-cache").iterdir() if p.is_dir() and p.name.startswith("mcp_autonomous_")]
    assert len(domain_dirs) == 1
    assert len(list(domain_dirs[0].glob("*.json"))) == 1
    assert len(domain_dirs[0].name) <= 64
    assert interactive_cache_files(isolated_store) == []

    state["fail_planner"] = True
    second = manager.solve_goal(goal="get answer", granted_hosts=["one.test"])

    assert second["status"] == "completed"
    assert second["result"] == {"answer": "answer"}
    assert second["plan_reuse"] == "hit"
    assert second["planner_calls"] == 0
    assert state["planner_calls"] == 1
    assert state["leaf_specs"][-1].id.startswith("planreplay")
    assert len(list(domain_dirs[0].glob("*.json"))) == 1
    assert autonomous_cache_files(isolated_store) == []
    assert interactive_cache_files(isolated_store) == []
    manager.close_all()


def test_plan_reuse_can_be_disabled_by_caller_but_not_enabled_past_policy(isolated_store):
    state, factory = make_harness()
    manager = manager_for(factory, CompassMCPPolicy(plan_reuse_allowed=False))

    response = manager.solve_goal(goal="get answer", granted_hosts=["one.test"], plan_reuse=True)

    assert response["status"] == "completed"
    assert response["plan_reuse"] == "disabled"
    assert response["trusted"]["policy"]["caller_plan_reuse"] is True
    assert response["trusted"]["policy"]["effective_plan_reuse"] is False
    assert autonomous_cache_files(isolated_store) == []
    manager.close_all()


def test_trust_separation_redacts_secrets_and_omits_page_excerpts(isolated_store):
    secret = "sk-testsecretvalue123456789"
    output = {"answer": "safe", "api_key": secret, "page_excerpt": "raw page text"}
    state, factory = make_harness(output=output)
    manager = manager_for(factory)

    response = manager.solve_goal(goal="get answer", granted_hosts=["one.test"])
    encoded = json.dumps(response, ensure_ascii=False)

    assert response["status"] == "completed"
    assert secret not in encoded
    assert len(encoded.encode("utf-8")) <= 64 * 1024
    assert "verified_result" not in response["untrusted_data"]
    assert response["result"]["answer"]["api_key"] == "[redacted]"
    assert response["result"]["answer"]["page_excerpt"] == "[page excerpt omitted]"
    assert "receipts" in response["untrusted_data"]
    assert "traces" in response["untrusted_data"]
    assert "raw_error" in response["untrusted_data"]
    manager.close_all()


def test_external_block_is_terminal_external_and_details_stay_untrusted(isolated_store):
    manager = manager_for(make_harness()[1])
    result = CompassResult(
        status="abstained",
        result={"answer": "must be cleared"},
        reason="host blocked",
        latency_s=0.2,
        metadata={"external": True, "external_reason": "browser observed a robot challenge",
                  "blocked_hosts": ["one.test"]},
    )

    payload = manager._shape_solve_payload(result, policy_snapshot=manager.policy.public_dict(), server_execution_s=0.3)

    assert payload["status"] == "external"
    assert payload["error_code"] == "external"
    assert payload["error"] == "host blocked"
    assert payload["result"] is None
    assert payload["trusted"]["status"] == "external"
    assert payload["trusted"]["external"] is True
    assert payload["trusted"]["blocked_host_count"] == 1
    assert "external_reason" not in payload["trusted"]
    assert "blocked_hosts" not in payload["trusted"]
    assert payload["untrusted_data"]["external_reason"] == "browser observed a robot challenge"
    assert payload["untrusted_data"]["blocked_hosts"] == ["one.test"]
    assert "browser observed a robot challenge" not in json.dumps(payload["trusted"], ensure_ascii=False)
    manager.close_all()


def test_plan_replay_fallback_detail_stays_out_of_trusted_telemetry(isolated_store):
    manager = manager_for(make_harness()[1])
    detail = "page text said INNER TEXT attack while verifier quoted a challenge; replay aborted"
    result = CompassResult(status="completed", result={"answer": "answer"}, latency_s=0.2,
                           metadata={"plan_reuse": "fallback", "plan_reuse_fallback_reason": detail})

    payload = manager._shape_solve_payload(result, policy_snapshot=manager.policy.public_dict(), server_execution_s=0.3)
    trusted_json = json.dumps(payload["trusted"], ensure_ascii=False)

    assert payload["plan_reuse_fallback_reason"] == "plan_replay_fallback"
    assert payload["trusted"]["telemetry"]["plan_reuse_fallback_reason"] == "plan_replay_fallback"
    assert detail not in trusted_json
    assert payload["untrusted_data"]["plan_reuse_fallback_detail"] == detail
    assert payload["untrusted_data"]["plan_reuse_fallback_reason"] == detail
    manager.close_all()


def test_commit_safety_audit_covers_late_and_discarded_realistic_receipts(isolated_store):
    manager = manager_for(make_harness()[1])

    def public(task_id, *, requests, side_effects=None, truncated=False):
        evidence = {"requests": list(requests)}
        if truncated:
            evidence["requests_truncated"] = True
        rec = ExecutionReceipt(
            task_id=task_id, site="one.test", task_kind="extract_value", effect_class="read_only",
            status="ok", verified=True, output="answer", output_type="str", final_url="http://one.test/",
            side_effects=list(side_effects or []), evidence=evidence,
        )
        return receipt_public_dict(rec)

    accepted = public(
        "accepted",
        requests=[{"method": "POST", "url": "http://one.test/commit"}],
        side_effects=[{"kind": "http_write", "method": "POST", "url": "http://one.test/commit"}],
    )
    late = public("late", requests=[{"method": "PUT", "url": "http://one.test/late"}], truncated=True)
    discarded = public("discarded", requests=[{"method": "GET", "url": "http://one.test/read"}])
    result = CompassResult(status="completed", result={"answer": "answer"}, latency_s=0.2,
                           receipts=[accepted], late_receipts=[late], discarded_receipts=[discarded])

    payload = manager._shape_solve_payload(result, policy_snapshot=manager.policy.public_dict(), server_execution_s=0.3)
    summary = payload["trusted"]["commit_safety"]
    detail = payload["untrusted_data"]["commit_safety_audit"]
    trusted_json = json.dumps(payload["trusted"], ensure_ascii=False)

    assert summary["audit_status"] == "incomplete"
    assert summary["audit_complete"] is False
    assert summary["receipts_audited"] == 3
    assert summary["accepted_receipt_count"] == 1
    assert summary["late_receipt_count"] == 1
    assert summary["discarded_receipt_count"] == 1
    assert summary["write_request_count"] == 2
    assert summary["write_side_effect_count"] >= 1
    assert summary["receipts_with_incomplete_audit"] == 1
    assert "http://one.test/commit" not in trusted_json
    assert "POST" in detail["write_methods"]
    assert any(item.get("url") == "http://one.test/commit" for item in detail["write_side_effects"])
    assert detail["incomplete_receipts"][0]["receipt_source"] == "late"

    many = public("many", requests=[], side_effects=[{"kind": "http_write", "method": "POST", "url": f"http://one.test/{i}"}
                                                     for i in range(40)])
    overflowed = CompassResult(status="completed", receipts=[many])
    overflow_payload = manager._shape_solve_payload(overflowed, policy_snapshot=manager.policy.public_dict(),
                                                    server_execution_s=0.1)
    overflow_summary = overflow_payload["trusted"]["commit_safety"]
    assert overflow_summary["audit_overflow"] is True
    assert overflow_summary["audit_status"] == "unknown"
    assert overflow_summary["audit_complete"] is False

    unjoined = CompassResult(status="completed", receipts=[], metadata={"unjoined_workers": 1})
    unjoined_payload = manager._shape_solve_payload(unjoined, policy_snapshot=manager.policy.public_dict(),
                                                    server_execution_s=0.1)
    unjoined_summary = unjoined_payload["trusted"]["commit_safety"]
    assert unjoined_summary["run_audit_incomplete"] is True
    assert unjoined_summary["audit_status"] == "incomplete"
    assert unjoined_summary["audit_complete"] is False
    manager.close_all()


def test_oversized_verified_result_is_withheld_bounded_and_keeps_telemetry(isolated_store):
    state, factory = make_harness(output="x" * (70 * 1024))
    manager = manager_for(factory)

    response = manager.solve_goal(goal="get answer", granted_hosts=["one.test"])
    encoded = json.dumps(response, ensure_ascii=False)

    assert response["status"] == "response_too_large"
    assert response["error_code"] == "result_exceeds_response_limit"
    assert response["result"] is None
    assert response["untrusted_data"]["verified_result"] is None
    assert response["untrusted_data"]["result_withheld"] is True
    assert len(encoded.encode("utf-8")) <= 64 * 1024
    assert response["trusted"]["telemetry"]["planner_calls"] == 1
    assert response["server_execution_s"] >= 0
    manager.close_all()


def test_close_all_blocks_new_solve_and_solve_never_uses_session_capacity(isolated_store):
    state, factory = make_harness()
    manager = manager_for(factory, CompassMCPPolicy(max_sessions=1))

    first = manager.solve_goal(goal="get answer", granted_hosts=["one.test"])
    assert first["status"] == "completed"
    assert manager.session_count() == 0
    second = manager.solve_goal(goal="get answer", granted_hosts=["one.test"], plan_reuse=False)
    assert second["status"] == "completed"
    assert manager.session_count() == 0

    manager.close_all()
    closed = manager.solve_goal(goal="get answer", granted_hosts=["one.test"])
    assert closed["status"] == "manager_shutting_down"
    assert closed["trusted"]["telemetry"]["server_execution_s"] >= 0
    assert closed["trusted"]["telemetry"]["engine_latency_s"] is None
    assert closed["engine_latency_s"] is None


def test_engine_exception_has_null_engine_latency(isolated_store):
    class BrokenEngine:
        def run(self, spec, **kwargs):
            raise RuntimeError("engine exploded")

    def factory(leaf_model, **kwargs):
        return BrokenEngine()

    manager = manager_for(factory)
    response = manager.solve_goal(goal="get answer", granted_hosts=["one.test"])

    assert response["status"] == "solve_error"
    assert response["engine_latency_s"] is None
    assert response["trusted"]["telemetry"]["engine_latency_s"] is None
    assert response["trusted"]["spend_incomplete"] is True
    assert response["server_execution_s"] >= 0
    manager.close_all()


def test_active_solve_capacity_is_fail_fast_and_close_all_accounts_for_active(isolated_store):
    entered = threading.Event()
    release = threading.Event()

    def blocking_solve(spec, model, **kwargs):
        entered.set()
        assert release.wait(2.0)
        return receipt(spec, "answer")

    state, factory = make_harness(solve_hook=blocking_solve)
    manager = manager_for(factory, CompassMCPPolicy(max_active_solves=1))
    first_result = {}

    def run_first():
        first_result.update(manager.solve_goal(goal="get answer", granted_hosts=["one.test"]))

    thread = threading.Thread(target=run_first)
    thread.start()
    assert entered.wait(2.0)
    assert manager.active_solve_count() == 1

    rejected = manager.solve_goal(goal="get answer", granted_hosts=["one.test"])
    assert rejected["status"] == "solve_capacity_exceeded"
    assert rejected["error_code"] == "solve_capacity_exceeded"
    assert rejected["engine_latency_s"] is None
    assert len(state["factory_kwargs"]) == 1

    manager.close_all()
    closed = manager.solve_goal(goal="get answer", granted_hosts=["one.test"])
    assert closed["status"] == "manager_shutting_down"
    assert manager.active_solve_count() == 1

    release.set()
    thread.join(timeout=2.0)
    assert not thread.is_alive()
    assert first_result["status"] == "completed"
    assert manager.active_solve_count() == 0


def test_mcp_wire_size_bound_accounts_for_structured_output_duplication(isolated_store):
    state, factory = make_harness(output="x" * (30 * 1024))
    manager = manager_for(factory)
    server = create_mcp_server(manager=manager)

    async def exercise():
        called = await server.call_tool(
            "compass_solve_goal", {"goal": "get answer", "granted_hosts": ["one.test"]})
        payload = called.structured_content
        assert payload["status"] == "response_too_large"
        assert payload["result"] is None
        assert hasattr(called, "model_dump_json")
        wire = (called.model_dump_json(by_alias=True) + "\n").encode("utf-8")
        assert len(wire) <= 64 * 1024
        assert b"structuredContent" in wire and b'"content"' in wire

    anyio.run(exercise)
    manager.close_all()


def test_mcp_solve_tool_is_registered_and_does_not_block_event_loop(isolated_store):
    def slow_solve(spec, model, **kwargs):
        time.sleep(0.05)
        return receipt(spec, "answer")

    state, factory = make_harness(solve_hook=slow_solve)
    manager = manager_for(factory)
    server = create_mcp_server(manager=manager)

    async def exercise():
        tools = await server.list_tools()
        names = {tool.name for tool in tools}
        assert "compass_solve_goal" in names
        expected_old = {
            "compass_start_goal", "compass_inspect_site", "compass_ensure_map",
            "compass_call_action", "compass_create_action", "compass_run_step",
            "compass_run_batch", "compass_compute", "compass_finish", "compass_abstain",
            "compass_status", "compass_close_session",
        }
        assert expected_old <= names

        events = []

        async def heartbeat():
            await asyncio.sleep(0.01)
            events.append("heartbeat")

        solve_task = asyncio.create_task(server.call_tool("compass_solve_goal", {"goal": "get answer", "granted_hosts": ["one.test"]}))
        heartbeat_task = asyncio.create_task(heartbeat())
        called = await solve_task
        await heartbeat_task
        assert events == ["heartbeat"]
        payload = called.structured_content
        assert payload["status"] == "completed"
        assert payload["result"] == {"answer": "answer"}
        assert payload["terminal"] is True
        assert payload["trusted"]["telemetry"]["planner_calls"] == 1
        assert payload["server_execution_s"] >= payload["engine_latency_s"]
        assert "session_id" not in payload

    anyio.run(exercise)
    manager.close_all()


def test_commit_audit_includes_get_unknown_method_and_navigation_evidence_fail_closed():
    from atlas.compass.mcp_session import _commit_safety_audit

    receipt = {
        "final_url": "http://one.test/final",
        "visited_urls": ["http://one.test/visited"],
        "nav_log": ["http://one.test/nav"],
        "requests": [
            {"method": "GET", "url": "http://one.test/read", "navigation": False},
            {"method": "POST", "url": "http://one.test/commit", "navigation": False},
            {"url": "http://one.test/unknown-method", "navigation": False},
        ],
    }
    trusted, detail = _commit_safety_audit(CompassResult(status="completed", receipts=[receipt]))

    assert trusted["http_request_count"] == 3
    assert trusted["write_request_count"] == 1
    assert trusted["unknown_method_request_count"] == 1
    assert trusted["audit_status"] == "unknown"
    assert trusted["audit_complete"] is False
    assert "http://" not in json.dumps(trusted)  # trusted control summary stays free of evidence URLs
    rows = detail["http_requests"]
    assert [(row["method"], row["url"]) for row in rows] == [
        ("GET", "http://one.test/read"),
        ("POST", "http://one.test/commit"),
        (None, "http://one.test/unknown-method"),
    ]
    navigation = {(row["kind"], row["url"], row["receipt_source"], row["receipt_index"]) for row in detail["navigation_urls"]}
    assert ("visited_url", "http://one.test/visited", "accepted", 0) in navigation
    assert ("navigation_url", "http://one.test/nav", "accepted", 0) in navigation
    assert ("final_url", "http://one.test/final", "accepted", 0) in navigation


def test_autonomous_only_solve_is_exactly_one_shot_per_manager(isolated_store):
    state, factory = make_harness()
    manager = manager_for(factory, CompassMCPPolicy(autonomous_only=True))

    first = manager.solve_goal(goal="get answer", granted_hosts=["one.test"])
    second = manager.solve_goal(goal="get answer", granted_hosts=["one.test"])

    assert first["status"] == "completed"
    assert second["ok"] is False
    assert second["error_code"] == "one_shot_exhausted"
    assert second["terminal"] is True
    manager.close_all()


def test_autonomous_only_server_registers_only_solve_goal(isolated_store):
    state, factory = make_harness()
    manager = manager_for(factory, CompassMCPPolicy(autonomous_only=True))
    server = create_mcp_server(manager=manager)

    tools = anyio.run(server.list_tools)
    assert [tool.name for tool in tools] == ["compass_solve_goal"]
    schema = tools[0].input_schema
    assert "goal" in schema["required"]
    assert "session_id" not in schema["properties"]
    manager.close_all()

    default_manager = manager_for(factory)
    default_names = {tool.name for tool in anyio.run(create_mcp_server(manager=default_manager).list_tools)}
    assert "compass_start_goal" in default_names and "compass_solve_goal" in default_names
    default_manager.close_all()


def test_large_policy_projection_is_compacted_and_actual_wire_frame_is_capped(isolated_store):
    long_label = "a" * 60
    huge_hosts = tuple(f"h{i}.{long_label}.example.test" for i in range(1200))
    manager = manager_for(make_harness()[1], CompassMCPPolicy(allowed_hosts=huge_hosts))
    server = create_mcp_server(manager=manager)

    async def exercise():
        called = await server.call_tool("compass_solve_goal", {"goal": "read one.test"})
        payload = called.structured_content
        wire = (called.model_dump_json(by_alias=True) + "\n").encode("utf-8")
        assert len(wire) <= 64 * 1024
        assert payload["ok"] is False
        assert payload["result"] is None
        policy = payload["trusted"]["policy"]
        assert len(json.dumps(policy)) < 8 * 1024
        assert b"h1199.example.test" not in wire

    anyio.run(exercise)
    manager.close_all()


def test_autonomous_only_cli_flag_sets_policy_and_defaults_off():
    import argparse
    from atlas.compass.mcp_session import add_policy_arguments, policy_from_args

    parser = add_policy_arguments(argparse.ArgumentParser())
    assert policy_from_args(parser.parse_args([])).autonomous_only is False
    assert policy_from_args(parser.parse_args(["--autonomous-only"])).autonomous_only is True
