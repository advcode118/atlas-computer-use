"""Offline tests for the hardened Compass MCP session manager and MCP tool surface."""

import json
import os
import queue
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import anyio
import pytest

from atlas import store
from atlas.compass import CompassEngine
from atlas.compass.mcp_server import create_mcp_server
from atlas.compass import plan_cache
from atlas.compass.mcp_session import MAX_GOAL_HOSTS, CompassMCPPolicy, CompassSessionManager
from atlas.compass.site_registry import SiteReport
from atlas.contract import ExecutionReceipt, infer_output_type


@pytest.fixture
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
    monkeypatch.setattr(store, "DB_URL", None)
    return tmp_path


class FakeRegistry:
    def __init__(self):
        self.inspected = []
        self.ensured = []

    def inspect_site(self, host, refresh=False):
        self.inspected.append(host)
        bare = host.split("#", 1)[0]
        return SiteReport(host=host, mapped=False, base_url=f"http://{bare}/")

    def ensure_map(self, host, start_url=None, stale=False):
        self.ensured.append((host, start_url, stale))
        return {"site": host, "version": 1}, {"mapped": True, "cost": 0.0, "error": None, "external": None}


def receipt(spec, output=None, *, evidence=None, status="ok", verified=True):
    value = output if status == "ok" else None
    if evidence is None:
        evidence = {"requests": [{"method": "GET", "url": spec.start_url or "http://one.test/"}]}
    return ExecutionReceipt(
        task_id=spec.id,
        site=(spec.site or "") + ("#" + spec.auth_state if spec.auth_state else ""),
        task_kind=spec.task_kind,
        effect_class=spec.effect_class,
        status=status,
        verified=verified,
        output=value,
        output_type=infer_output_type(value),
        final_url=spec.start_url,
        final_text=str(value or ""),
        session_id=spec.session_id,
        errors=[] if status == "ok" else ["leaf failed"],
        evidence=dict(evidence),
        llm_calls=0.0,
        usd=0.0,
    )


def make_harness(output=None, solve_hook=None):
    state = {"calls": [], "registry": FakeRegistry()}
    output = {"price": 5} if output is None else output

    def solve(spec, model, **kwargs):
        state["calls"].append(spec.id)
        if solve_hook is not None:
            return solve_hook(spec, model, **kwargs)
        return receipt(spec, output)

    def factory(leaf_model):
        return CompassEngine(leaf_model=leaf_model, solve_step=solve, registry=state["registry"])

    return state, factory


def manager_for(factory, policy=None, now=None):
    return CompassSessionManager(policy or CompassMCPPolicy(), engine_factory=factory, now=now)


def start(manager, goal="read one.test price", **kwargs):
    response = manager.start_session(goal=goal, **kwargs)
    assert response["ok"], response.get("error")
    return response


def run_step(manager, session_id, action_id="read", output_task="read price"):
    return manager.execute_action(session_id, {
        "type": "run_step", "id": action_id, "task": output_task,
        "site": "one.test", "start_url": "http://one.test/",
    })


def finish(manager, session_id, result, sources=("read",), action_id="finish", depends=None):
    return manager.execute_action(session_id, {
        "type": "finish", "id": action_id, "result": result,
        "sources": list(sources), "depends_on": list(depends if depends is not None else sources),
    })


def cache_files(root):
    cache_dir = Path(root) / "compass-plan-cache"
    return sorted(cache_dir.rglob("*.json")) if cache_dir.exists() else []


def interactive_cache_files(root):
    cache_dir = Path(root) / "compass-plan-cache" / "interactive_mcp"
    return sorted(cache_dir.glob("*.json")) if cache_dir.exists() else []


def autonomous_cache_files(root):
    cache_dir = Path(root) / "compass-plan-cache"
    return sorted(cache_dir.glob("*.json")) if cache_dir.exists() else []


def test_goal_commit_gate_runs_before_any_leaf_and_server_forces_commit_off(isolated_store):
    state, factory = make_harness()
    manager = manager_for(factory)

    response = manager.start_session(goal="purchase the item on one.test", commit_approved=True)

    assert response["terminal"] is True
    assert response["status"] == "approval_required"
    assert response["result"] is None
    assert response["trusted"]["policy"]["commit_approval_forced_off"] is True
    assert response["trusted"]["policy"]["effective_commit_approved"] is False
    assert state["calls"] == []


def test_forced_off_commit_approval_blocks_external_commit_before_leaf(isolated_store):
    state, factory = make_harness()
    manager = manager_for(factory)
    response = start(manager, "read one.test price", commit_approved=True, granted_hosts=["one.test"])

    blocked = manager.execute_action(response["session_id"], {
        "type": "run_step", "id": "buy", "task": "purchase the item", "site": "one.test",
        "start_url": "http://one.test/", "task_kind": "mutate", "effect_class": "external_commit",
    })
    assert blocked["terminal"] is True
    assert blocked["status"] == "approval_required"
    assert blocked["action"]["status"] == "blocked_policy"
    assert state["calls"] == []


def test_server_policy_intersects_hosts_and_rejects_auth_state_escalation(isolated_store):
    state, factory = make_harness()
    policy = CompassMCPPolicy(allowed_hosts=("one.test",), allowed_auth_states=("member",))
    manager = manager_for(factory, policy)

    response = start(manager, "read one.test price", granted_hosts=["one.test", "evil.test"])
    assert response["trusted"]["policy"]["effective_granted_hosts"] == ["one.test"]
    assert response["trusted"]["policy"]["dropped_granted_hosts"] == ["evil.test"]

    blocked = manager.execute_action(response["session_id"], {
        "type": "run_step", "id": "evil", "task": "read", "site": "evil.test",
        "start_url": "http://evil.test/",
    })
    assert blocked["ok"] is False
    assert blocked["status"] == "blocked_policy"
    assert state["calls"] == []

    bad_auth = manager.start_session(goal="read one.test price", granted_auth_states=["admin"])
    assert bad_auth["ok"] is False
    assert bad_auth["status"] == "policy_violation"

    outside_goal = manager.start_session(goal="read evil.test price")
    assert outside_goal["ok"] is False
    assert outside_goal["status"] == "policy_violation"


def test_cold_interactive_flow_saves_plan_and_warm_start_replays_without_model_cost(isolated_store):
    state, factory = make_harness()
    manager = manager_for(factory)
    first = start(manager)
    sid = first["session_id"]

    inspected = manager.execute_action(sid, {"type": "inspect_site", "id": "inspect", "host": "one.test"})
    assert inspected["status"] == "ok"
    step = run_step(manager, sid)
    assert step["status"] == "ok"
    calc = manager.execute_action(sid, {
        "type": "compute", "id": "calc", "expression": "x",
        "inputs": {"x": "@read.output.price"}, "depends_on": ["read"],
    })
    assert calc["status"] == "ok"
    assert calc["untrusted_observation"]["action_output"] == 5
    done = finish(manager, sid, {"answer": "@calc.output"}, sources=("calc",), depends=("calc",))

    assert done["status"] == "completed"
    assert done["terminal"] is True
    assert done["result"] == {"answer": 5}
    assert done["plan_save"] == "saved"
    assert len(cache_files(isolated_store)) == 1

    calls_before = len(state["calls"])
    second = manager.start_session(goal="read one.test price")
    assert second["terminal"] is True
    assert second["status"] == "completed"
    assert second["result"] == {"answer": 5}
    assert second["plan_reuse"] == "hit"
    assert second["spend"]["planner_calls"] == 0
    assert second["spend"]["leaf_llm_calls"] == 0.0
    # Replay re-verifies the physical read-only leaf deterministically, but spends no model calls.
    assert state["calls"][-1].startswith("planreplay")
    assert len(state["calls"]) == calls_before + 1


def test_server_host_policy_is_enforced_during_cached_plan_replay(isolated_store):
    state, factory = make_harness()
    unrestricted = manager_for(factory)
    first = start(unrestricted, "read the price")
    sid = first["session_id"]
    step = unrestricted.execute_action(sid, {
        "type": "run_step", "id": "read", "task": "read price", "site": "evil.test",
        "start_url": "http://evil.test/",
    })
    assert step["status"] == "ok"
    assert finish(unrestricted, sid, {"answer": "@read.output.price"})["status"] == "completed"
    assert len(cache_files(isolated_store)) == 1

    calls_before = list(state["calls"])
    restricted = manager_for(factory, CompassMCPPolicy(allowed_hosts=("one.test",)))
    replay = restricted.start_session(goal="read the price")
    assert replay["terminal"] is False
    assert replay["status"] == "active"
    assert replay["plan_reuse"] == "fallback"
    assert "server policy" in (replay["plan_reuse_fallback_reason"] or "")
    assert state["calls"] == calls_before
    assert json.loads(cache_files(isolated_store)[0].read_text())["status"] == "active"


def test_ungrounded_finish_is_refused_with_diagnostic_and_repair_succeeds(isolated_store):
    state, factory = make_harness()
    manager = manager_for(factory)
    sid = start(manager)["session_id"]
    assert run_step(manager, sid)["status"] == "ok"

    bad = finish(manager, sid, {"answer": "copied literal"})
    assert bad["terminal"] is False
    assert bad["status"] == "refused"
    assert bad["diagnostic"]["class"] == "finish_wiring"
    assert "@read.output" in bad["available_finish_refs"]

    repaired = finish(manager, sid, {"answer": "@read.output.price"})
    assert repaired["terminal"] is True
    assert repaired["status"] == "completed"
    assert repaired["result"] == {"answer": 5}


def test_canonical_duplicate_bad_finish_terminates_fail_closed(isolated_store):
    state, factory = make_harness()
    manager = manager_for(factory)
    sid = start(manager)["session_id"]
    assert run_step(manager, sid)["status"] == "ok"

    first = finish(manager, sid, {"answer": "copied literal"})
    assert first["status"] == "refused"
    second = finish(manager, sid, {"answer": "copied literal"})
    assert second["terminal"] is True
    assert second["status"] == "abstained"
    assert second["result"] is None
    assert "literal or ungrounded" in second["reason"]


def test_distinct_bad_finish_exhaustion_terminates_fail_closed(isolated_store):
    state, factory = make_harness()
    manager = manager_for(factory)
    sid = start(manager, max_finish_repairs=1)["session_id"]
    assert run_step(manager, sid)["status"] == "ok"

    assert finish(manager, sid, {"answer": "first literal"})["status"] == "refused"
    second = finish(manager, sid, {"answer": 42})
    assert second["terminal"] is True
    assert second["status"] == "abstained"
    assert second["result"] is None
    assert second["diagnostics"]["finish_repairs_used"] == 1


@pytest.mark.parametrize("payload,reason", [
    ({"answer": "invented"}, "evidence unavailable"),
    ({"found": False}, "not found"),
])
def test_abstain_withholds_ungrounded_payloads_and_unverified_not_found(isolated_store, payload, reason):
    state, factory = make_harness()
    manager = manager_for(factory)
    sid = start(manager)["session_id"]
    assert run_step(manager, sid)["status"] == "ok"

    response = manager.execute_action(sid, {
        "type": "abstain", "id": "abstain", "result": payload,
        "reason": reason, "sources": ["read"], "depends_on": ["read"],
    })
    assert response["terminal"] is True
    assert response["status"] == "abstained"
    assert response["result"] is None
    assert "withheld" in response["reason"]


@pytest.mark.parametrize("evidence", [
    {"requests": [{"method": "POST", "url": "http://one.test/"}]},
    {},
])
def test_unclean_raw_request_audit_blocks_plan_save_but_not_grounded_finish(isolated_store, evidence):
    def unclean_receipt(spec, model, **kwargs):
        return receipt(spec, {"price": 5}, evidence=evidence)

    state, factory = make_harness(solve_hook=unclean_receipt)
    manager = manager_for(factory)
    sid = start(manager)["session_id"]
    assert run_step(manager, sid)["status"] == "ok"
    done = finish(manager, sid, {"answer": "@read.output.price"})
    assert done["status"] == "completed"
    assert done["plan_save"].startswith("ineligible:")
    assert cache_files(isolated_store) == []


def test_session_lifecycle_invalid_closed_ttl_and_max_sessions(isolated_store):
    now = [100.0]
    state, factory = make_harness()
    policy = CompassMCPPolicy(max_sessions=1, session_ttl_s=5.0)
    manager = manager_for(factory, policy, now=lambda: now[0])

    assert manager.execute_action("missing", {"type": "compute", "expression": "1"})["status"] == "invalid_session"
    first = start(manager)
    second = manager.start_session(goal="read one.test price")
    assert second["ok"] is False
    assert second["status"] == "session_limit"

    closed = manager.close_session(first["session_id"])
    assert closed["status"] == "closed"
    after_close = manager.execute_action(first["session_id"], {"type": "compute", "expression": "1"})
    assert after_close["ok"] is False
    assert after_close["terminal"] is True

    replacement = manager.start_session(goal="read one.test price")
    assert replacement["ok"] is True  # closed sessions are pruned before enforcing the ceiling
    now[0] += 6.0
    expired = manager.session_status(replacement["session_id"])
    assert expired["ok"] is False
    assert expired["status"] == "session_expired"


def test_idle_ttl_eviction_runs_without_another_session_call(isolated_store):
    state, factory = make_harness()
    manager = manager_for(factory, CompassMCPPolicy(session_ttl_s=0.12))
    sid = start(manager)["session_id"]
    deadline = time.monotonic() + 1.5
    while sid in manager._sessions and time.monotonic() < deadline:
        time.sleep(0.02)
    assert sid not in manager._sessions
    manager.close_all()


def test_step_budget_exhaustion_rejects_further_actions_fail_closed(isolated_store):
    state, factory = make_harness()
    manager = manager_for(factory)
    sid = start(manager, max_steps=1)["session_id"]
    assert run_step(manager, sid)["status"] == "ok"

    exhausted = manager.execute_action(sid, {"type": "compute", "id": "calc", "expression": "1"})
    assert exhausted["terminal"] is True
    assert exhausted["status"] == "failed"
    assert "sanity ceiling" in (exhausted["reason"] or "")


def test_concurrent_calls_on_one_session_are_serialized(isolated_store):
    events = []
    events_lock = threading.Lock()

    def slow_receipt(spec, model, **kwargs):
        with events_lock:
            events.append(("start", spec.id))
        time.sleep(0.03)
        with events_lock:
            events.append(("end", spec.id))
        return receipt(spec, {"price": 5})

    state, factory = make_harness(solve_hook=slow_receipt)
    manager = manager_for(factory)
    sid = start(manager)["session_id"]
    responses = []

    def invoke(action_id):
        responses.append(run_step(manager, sid, action_id=action_id, output_task=f"read price {action_id}"))

    threads = [threading.Thread(target=invoke, args=(f"read-{i}",)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert all(response["status"] == "ok" for response in responses)
    assert len(events) == 4
    for index in range(0, 4, 2):
        assert events[index][0] == "start"
        assert events[index + 1][0] == "end"
        assert events[index][1] == events[index + 1][1]


def test_payloads_are_json_serializable_bounded_and_redact_secret_shaped_data(isolated_store):
    secret = "sk-testsecretvalue123456789"
    state, factory = make_harness(output={"price": 5, "api_key": secret, "token_text": secret})
    manager = manager_for(factory)
    sid = start(manager)["session_id"]
    response = run_step(manager, sid)
    encoded = json.dumps(response, ensure_ascii=False)

    assert secret not in encoded
    assert len(encoded.encode("utf-8")) <= 64 * 1024
    assert response["untrusted_observation"]["action_output"]["api_key"] == "[redacted]"


def test_mcp_server_registers_all_tools_and_calls_end_to_end(isolated_store):
    state, factory = make_harness()
    manager = manager_for(factory)
    server = create_mcp_server(manager=manager)

    async def exercise():
        tools = await server.list_tools()
        names = {tool.name for tool in tools}
        expected = {
            "compass_start_goal", "compass_solve_goal", "compass_inspect_site", "compass_ensure_map",
            "compass_call_action", "compass_create_action", "compass_run_step",
            "compass_run_batch", "compass_compute", "compass_finish", "compass_abstain",
            "compass_status", "compass_close_session",
        }
        assert names == expected
        started = await server.call_tool("compass_start_goal", {"goal": "read one.test price"})
        payload = started.structured_content
        assert payload["status"] == "active"
        sid = payload["session_id"]
        stepped = await server.call_tool("compass_run_step", {
            "session_id": sid, "task": "read price", "site": "one.test", "start_url": "http://one.test/",
            "step_id": "read",
        })
        assert stepped.structured_content["status"] == "ok"
        finished = await server.call_tool("compass_finish", {
            "session_id": sid, "result": {"answer": "@read.output.price"}, "sources": ["read"],
        })
        assert finished.structured_content["status"] == "completed"
        assert finished.structured_content["result"] == {"answer": 5}
        status = await server.call_tool("compass_status", {"session_id": sid})
        assert status.structured_content["budgets"]["steps_used"] == 1
        closed = await server.call_tool("compass_close_session", {"session_id": sid})
        assert closed.structured_content["closed"] is True
        assert closed.structured_content["status"] == "completed"

    anyio.run(exercise)

# ------------------------------ Astra R1 regression coverage ------------------------------


def test_operator_allowlist_requires_exact_host_port_and_explicit_wildcard(isolated_store):
    state, factory = make_harness()
    exact = manager_for(factory, CompassMCPPolicy(allowed_hosts=("example.com:8443",), allow_commit_approval=True))
    assert exact.start_session(goal="read example.com data")["error_code"] == "policy_violation"
    assert exact.start_session(goal="read www.example.com:8443 data")["error_code"] == "policy_violation"
    assert start(exact, "read http://example.com:8443 data")["status"] == "active"

    wildcard = manager_for(factory, CompassMCPPolicy(allowed_hosts=("*.example.com",), allow_commit_approval=True))
    assert start(wildcard, "read api.example.com data")["status"] == "active"
    assert wildcard.start_session(goal="read example.com data")["error_code"] == "policy_violation"
    assert wildcard.start_session(goal="read otherexample.com data")["error_code"] == "policy_violation"


def test_operator_policy_discards_redirected_off_scope_receipt(isolated_store):
    def redirected(spec, model, **kwargs):
        rec = receipt(spec, {"price": 5}, evidence={
            "requests": [{"method": "GET", "url": spec.start_url}],
            "visited_urls": ["http://evil.example/"],
            "redirect_chain": ["http://one.test/", "http://evil.example/"],
        })
        rec.final_url = "http://evil.example/"
        return rec

    state, factory = make_harness(solve_hook=redirected)
    manager = manager_for(factory, CompassMCPPolicy(allowed_hosts=("one.test",), allow_commit_approval=True))
    sid = start(manager, "read one.test price")["session_id"]
    response = run_step(manager, sid)
    assert response["status"] == "failed"
    assert response["untrusted_observation"]["action_output"] is None
    discarded = response["untrusted_data"]["discarded_receipts"]
    assert discarded and "outside the operator allowed host scope" in discarded[-1]["discard_reason"]
    assert "@read.output" not in (response.get("available_finish_refs") or [])


def test_private_catalog_denial_is_precheck_uniform_and_nondisclosing(isolated_store):
    state, factory = make_harness()
    manager = manager_for(factory, CompassMCPPolicy(allowed_hosts=("one.test",), allow_commit_approval=True))
    sid = start(manager, "read one.test price")["session_id"]
    secret_action_id = "evil.test#member:private-action"
    called = manager.execute_action(sid, {
        "type": "call_action", "id": "call", "action_id": secret_action_id,
        "params": {"secret_param": "value"},
    })
    assert called["status"] in {"blocked_policy", "failed"}
    assert called["error"] == "private action catalog access denied by host/auth policy"
    encoded = json.dumps(called)
    assert "private-action" not in encoded and "secret_param" not in encoded
    inspected = manager.execute_action(sid, {"type": "inspect_site", "id": "i", "host": "evil.test", "auth_state": "member"})
    assert inspected["status"] == "blocked_policy"
    assert inspected["error"] == "private action catalog access denied by host/auth policy"


def test_interactive_plans_are_physically_namespaced_from_autonomous_cache(isolated_store):
    state, factory = make_harness()
    manager = manager_for(factory)
    sid = start(manager)["session_id"]
    assert run_step(manager, sid)["status"] == "ok"
    assert finish(manager, sid, {"answer": "@read.output.price"})["plan_save"] == "saved"
    interactive = interactive_cache_files(isolated_store)
    assert len(interactive) == 1
    assert autonomous_cache_files(isolated_store) == []
    record = json.loads(interactive[0].read_text())
    assert record["trust_domain"] == plan_cache.INTERACTIVE_MCP_TRUST_DOMAIN
    assert plan_cache.load(record["key"], trust_domain=plan_cache.AUTONOMOUS_TRUST_DOMAIN) is None
    assert plan_cache.load(record["key"], trust_domain=plan_cache.INTERACTIVE_MCP_TRUST_DOMAIN) is not None


def test_physical_ensure_map_disqualifies_interactive_plan_save(isolated_store):
    state, factory = make_harness()
    manager = manager_for(factory)
    sid = start(manager)["session_id"]
    mapped = manager.execute_action(sid, {
        "type": "ensure_map", "id": "map", "host": "one.test", "start_url": "http://one.test/",
    })
    assert mapped["status"] == "ok"
    assert state["registry"].ensured
    assert run_step(manager, sid)["status"] == "ok"
    done = finish(manager, sid, {"answer": "@read.output.price"})
    assert done["status"] == "completed"
    assert done["plan_save"] == "ineligible:unaudited_physical_map"


def test_verified_result_is_exact_and_oversize_result_is_explicit_error(isolated_store):
    items = [{"i": i, "name": "item-%02d" % i} for i in range(33)]
    state, factory = make_harness(output=items)
    manager = manager_for(factory)
    sid = start(manager)["session_id"]
    assert run_step(manager, sid)["status"] == "ok"
    done = finish(manager, sid, {"answer": "@read.output"})
    assert done["status"] == "completed"
    assert done["result"] == {"answer": items}
    assert len(done["result"]["answer"]) == 33

    large = "x" * (70 * 1024)
    state, factory = make_harness(output=large)
    manager = manager_for(factory)
    sid = start(manager)["session_id"]
    assert run_step(manager, sid)["status"] == "ok"
    too_large = finish(manager, sid, {"answer": "@read.output"})
    assert too_large["status"] == "response_too_large"
    assert too_large["error_code"] == "result_exceeds_response_limit"
    assert too_large["result"] is None
    assert too_large["untrusted_data"]["verified_result_size_bytes"] > 64 * 1024


def test_input_admission_caps_and_terminal_start_skips_inventory_refresh(isolated_store):
    state, factory = make_harness()
    manager = manager_for(factory)
    assert manager.start_session(goal="x" * (8 * 1024 + 1))["error_code"] == "invalid_request"
    assert manager.start_session(goal="read one.test", metadata={"blob": "x" * (9 * 1024)})["error_code"] == "invalid_request"
    many_hosts = " ".join(f"h{i}.example.com" for i in range(17))
    assert manager.start_session(goal="read " + many_hosts)["error_code"] == "invalid_request"

    sid = start(manager)["session_id"]
    assert run_step(manager, sid)["status"] == "ok"
    assert finish(manager, sid, {"answer": "@read.output.price"})["status"] == "completed"
    inspections_before = len(state["registry"].inspected)
    warm = start(manager)
    assert warm["status"] == "completed"
    assert len(state["registry"].inspected) == inspections_before
    action_error = manager.execute_action(sid, {"type": "run_step", "id": "big", "task": "x" * (33 * 1024)})
    assert action_error["error_code"] in {"invalid_request", "session_closed"}


def test_secret_query_params_keys_and_page_excerpts_are_redacted(isolated_store):
    output = {
        "url": "http://one.test/?token=abc123&ok=1&api_key=shhh",
        "nested": {"session": "abc123"},
        "page_excerpt": "raw page text that must not be returned",
    }
    state, factory = make_harness(output=output)
    manager = manager_for(factory)
    sid = start(manager)["session_id"]
    assert run_step(manager, sid)["status"] == "ok"
    encoded = json.dumps(manager.session_status(sid), ensure_ascii=False)
    assert "abc123" not in encoded and "shhh" not in encoded
    assert "token=[redacted]" in encoded and "api_key=[redacted]" in encoded
    assert "raw page text" not in encoded


def test_control_plane_separates_untrusted_page_data(isolated_store):
    state, factory = make_harness(output={"price": 5})
    manager = manager_for(factory)
    sid = start(manager)["session_id"]
    assert run_step(manager, sid)["status"] == "ok"
    done = finish(manager, sid, {"answer": "@read.output.price"})
    assert done["trusted"]["trust_domain"] == "server_control_plane"
    for key in ("session_id", "status", "terminal", "error_code", "plan_reuse", "plan_save", "budgets", "hint", "available_finish_refs"):
        assert key in done["trusted"]
    assert done["untrusted_data"]["data_trust"] == "untrusted_page_derived"
    assert done["untrusted_data"]["verified_result"] == {"answer": 5}
    assert done["result_trust"] == "untrusted_page_derived"
    assert "receipts" in done["untrusted_data"]


def test_interactive_repeated_failure_and_no_progress_are_shared_with_run(isolated_store):
    def failing(spec, model, **kwargs):
        return receipt(spec, status="failed", verified=False)

    state, factory = make_harness(solve_hook=failing)
    manager = manager_for(factory)
    sid = start(manager)["session_id"]
    for index in range(2):
        response = manager.execute_action(sid, {
            "type": "run_step", "id": f"read{index}", "task": "read price", "site": "one.test",
            "start_url": "http://one.test/",
        })
        assert response["status"] in {"failed", "skipped"}
    calls_before = len(state["calls"])
    third = manager.execute_action(sid, {
        "type": "run_step", "id": "read2", "task": "read price", "site": "one.test",
        "start_url": "http://one.test/",
    })
    assert third["terminal"] is True
    assert third["status"] in {"failed", "abstained"}
    assert "no progress" in (third.get("reason") or "")
    assert len(state["calls"]) == calls_before


def test_close_all_sets_shutdown_admission_gate(isolated_store):
    state, factory = make_harness()
    manager = manager_for(factory)
    assert start(manager)["status"] == "active"
    manager.close_all()
    rejected = manager.start_session(goal="read one.test price")
    assert rejected["error_code"] == "manager_shutting_down"


def test_diagnostic_payloads_have_consistent_low_level_keys(isolated_store):
    state, factory = make_harness()
    manager = manager_for(factory)
    sid = start(manager)["session_id"]
    assert run_step(manager, sid)["status"] == "ok"
    bad = finish(manager, sid, {"answer": "copied literal"})
    diagnostic = bad["diagnostic"]
    for key in ("failure_class", "hint", "recoverable", "auto_retry_readonly", "fast_fail_external", "untrusted_observation"):
        assert key in diagnostic
    assert diagnostic["failure_class"] == "finish_wiring"


def test_stdio_subprocess_json_rpc_framing_and_commit_gate(isolated_store):
    env = dict(os.environ)
    atlas_root = str(Path(__file__).resolve().parents[1])
    env["PYTHONPATH"] = atlas_root + os.pathsep + env.get("PYTHONPATH", "")
    frames = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-03-26", "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "0"},
        }},
        {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
            "name": "compass_start_goal",
            "arguments": {"goal": "purchase the item on one.test", "commit_approved": True},
        }},
    ]
    proc = subprocess.Popen(
        [sys.executable, "-m", "atlas.compass.mcp_server"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
    )
    lines: queue.Queue[bytes] = queue.Queue()

    def reader():
        for line in proc.stdout:
            lines.put(line)

    threading.Thread(target=reader, daemon=True).start()
    responses = []
    try:
        for frame in frames:
            proc.stdin.write(json.dumps(frame, separators=(",", ":")).encode() + bytes([10]))
            proc.stdin.flush()
            if "id" in frame:
                line = lines.get(timeout=10)
                assert line.startswith(b"{"), line[:200]
                message = json.loads(line)
                assert message.get("jsonrpc") == "2.0"
                responses.append(message)
    finally:
        proc.stdin.close()
        proc.wait(timeout=10)
        stderr = proc.stderr.read()
    assert proc.returncode in (0, 2), stderr.decode(errors="replace")[-500:]
    by_id = {message.get("id"): message for message in responses if "id" in message}
    assert len(by_id[2]["result"]["tools"]) == 13
    content = by_id[3]["result"]["structuredContent"]
    assert content["status"] == "approval_required"
    assert content["error_code"] == "approval_required"


class _StdioMCPClient:
    def __init__(self, proc):
        self.proc = proc
        self.stdout_lines: list[bytes] = []
        self.responses: queue.Queue[bytes] = queue.Queue()
        self.next_id = 0
        self.reader = threading.Thread(target=self._read_stdout, daemon=True)
        self.reader.start()

    def _read_stdout(self):
        for line in self.proc.stdout:
            self.stdout_lines.append(line)
            self.responses.put(line)

    def _write(self, frame):
        self.proc.stdin.write(json.dumps(frame, separators=(",", ":")).encode() + bytes([10]))
        self.proc.stdin.flush()

    def request(self, method, params):
        self.next_id += 1
        request_id = self.next_id
        self._write({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        while True:
            line = self.responses.get(timeout=15)
            if not line.startswith(b"{"):
                raise AssertionError(f"non-JSON-RPC stdout frame: {line[:200]!r}")
            message = json.loads(line)
            assert message.get("jsonrpc") == "2.0"
            if message.get("id") == request_id:
                return message

    def notify(self, method, params=None):
        self._write({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def initialize(self):
        response = self.request("initialize", {
            "protocolVersion": "2025-03-26", "capabilities": {},
            "clientInfo": {"name": "pytest-offline-client", "version": "0"},
        })
        assert "result" in response, response
        self.notify("notifications/initialized")

    def call_tool(self, name, arguments):
        message = self.request("tools/call", {"name": name, "arguments": arguments})
        assert "error" not in message, message
        result = message.get("result") or {}
        assert result.get("isError") is not True, result
        return result["structuredContent"]

    def close(self):
        if self.proc.poll() is None:
            try:
                self.proc.stdin.close()
            except (BrokenPipeError, OSError):
                pass
            try:
                self.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
                raise
        self.reader.join(timeout=5)
        stderr = self.proc.stderr.read()
        return self.proc.returncode, stderr


def _offline_action_sitecustomize() -> str:
    return textwrap.dedent(r'''
        import json
        import os
        import re
        from pathlib import Path

        from atlas import auth, store
        from atlas.compass import mcp_session
        from atlas.compass.engine import CompassEngine as RealCompassEngine
        from atlas.compass.site_registry import SiteRegistry, normalize_site_key
        from atlas.contract import ExecutionReceipt, infer_output_type

        ROOT = Path(os.environ["ATLAS_COMPASS_MCP_TEST_ROOT"])
        SECRET = "sk-testsecretvalue123456789"
        ANSWER_SIG = {"fields": {
            "date": {"kind": "str"},
            "item": {"kind": "str"},
            "api_key": {"kind": "str"},
        }}


        class OfflineRegistry(SiteRegistry):
            def ensure_map(self, host, start_url=None, *, stale=False, allowed_hosts=None):
                key = normalize_site_key(host)
                bare, _state = auth.split(key)
                if not store.get(key):
                    version = store.save(key, {
                        "host": key,
                        "base_url": "http://" + bare + "/",
                        "templates": [],
                        "connectors": [],
                        "pages": [],
                    }, None, [], 0.0, status="candidate")
                    store.activate(key, version, reason="offline-mcp-test")
                return store.get(key), {
                    "mapped": True,
                    "cached": True,
                    "reused": True,
                    "cost": 0.0,
                    "error": None,
                    "external": None,
                }


        def offline_receipt(spec, output):
            return ExecutionReceipt(
                task_id=spec.id,
                site=spec.site or "",
                task_kind=spec.task_kind,
                effect_class=spec.effect_class,
                status="ok",
                verified=True,
                output=output,
                output_type=infer_output_type(output),
                final_url=spec.start_url,
                final_text=json.dumps(output, sort_keys=True),
                session_id=spec.session_id,
                errors=[],
                evidence={"requests": [{"method": "GET", "url": spec.start_url or "http://one.test/"}]},
                llm_calls=0.0,
                usd=0.0,
            )


        def solve(spec, model, **kwargs):
            forced = getattr(spec, "forced_params", None) or {}
            item = str(forced.get("item") or "")
            if not item:
                match = re.search(r"/items/([^/?#]+)", spec.start_url or "")
                item = match.group(1) if match else "alpha"
            if spec.id == "make":
                script = ROOT / "created_action.py"
                script.write_text("def run(page, params):\n    return params\n", encoding="utf-8")
                contract = {
                    "task_kind": spec.task_kind,
                    "effect_class": spec.effect_class,
                    "start_url": spec.start_url,
                }
                key = store.save_shape(
                    spec.site,
                    "read metadata for {item}",
                    None,
                    {"item": item},
                    str(script),
                    ANSWER_SIG,
                    spec.task,
                    step_contract=contract,
                )
                if not key:
                    raise RuntimeError("offline shape save failed")
                indexed = store.index_task(
                    spec.site,
                    spec.task,
                    key,
                    {"item": item},
                    {**ANSWER_SIG, "_start_url": spec.start_url},
                )
                if not indexed:
                    raise RuntimeError("offline shape indexing failed")
            return offline_receipt(spec, {
                "item": item,
                "date": "2026-01-10",
                "api_key": SECRET,
            })


        REGISTRY = OfflineRegistry()

        def make_engine(leaf_model, *, operator_allowed_hosts=None):
            return RealCompassEngine(
                leaf_model=leaf_model, solve_step=solve, registry=REGISTRY,
                operator_allowed_hosts=operator_allowed_hosts,
            )

        mcp_session.CompassEngine = make_engine
    ''')


def test_stdio_json_rpc_cold_create_compute_finish_then_warm_action_reuse(tmp_path):
    shim_dir = tmp_path / "sitecustomize-shim"
    shim_dir.mkdir()
    (shim_dir / "sitecustomize.py").write_text(_offline_action_sitecustomize(), encoding="utf-8")

    env = dict(os.environ)
    atlas_root = str(Path(__file__).resolve().parents[1])
    pythonpath = [str(shim_dir), atlas_root]
    if env.get("PYTHONPATH"):
        pythonpath.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(pythonpath)
    env["ATLAS_DB"] = str(tmp_path / "atlas.db")
    env["ATLAS_SCRIPT_CACHE"] = str(tmp_path / "script-cache")
    env["ATLAS_EXPORT"] = str(tmp_path / "maps")
    env["ATLAS_EXPORT_PRIVATE"] = str(tmp_path / "maps-private")
    env["ATLAS_PLAN_CACHE_DIR"] = str(tmp_path / "plans")
    env["ATLAS_COMPASS_MCP_TEST_ROOT"] = str(tmp_path)
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("ATLAS_DB_URL", None)

    proc = subprocess.Popen(
        [sys.executable, "-m", "atlas.compass.mcp_server", "--allow-host", "one.test", "--max-sessions", "4"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
    )
    client = _StdioMCPClient(proc)
    secret = b"sk-testsecretvalue123456789"
    try:
        client.initialize()

        listed = client.request("tools/list", {})
        assert "error" not in listed, listed
        tools = listed["result"]["tools"]
        by_name = {tool["name"]: tool for tool in tools}
        assert set(by_name) == {
            "compass_start_goal", "compass_solve_goal", "compass_inspect_site", "compass_ensure_map",
            "compass_call_action", "compass_create_action", "compass_run_step",
            "compass_run_batch", "compass_compute", "compass_finish", "compass_abstain",
            "compass_status", "compass_close_session",
        }
        for tool in tools:
            assert tool["description"].strip()
            assert tool["inputSchema"]["type"] == "object"
        start_schema = by_name["compass_start_goal"]["inputSchema"]
        assert "complete web-evidence goal" in start_schema["properties"]["goal"]["description"]
        call_schema = by_name["compass_call_action"]["inputSchema"]
        assert "action_id" in call_schema["required"]
        assert "Canonical action_id" in call_schema["properties"]["action_id"]["description"]
        assert "stored_action_id" not in call_schema["properties"]
        create_schema = by_name["compass_create_action"]["inputSchema"]
        assert {"session_id", "site", "task", "params"}.issubset(set(create_schema["required"]))
        compute_schema = by_name["compass_compute"]["inputSchema"]
        assert "date_diff_days" in compute_schema["properties"]["expression"]["description"]

        cold = client.call_tool("compass_start_goal", {
            "goal": "Use one.test to compute the alpha date delta",
            "granted_hosts": ["one.test"],
        })
        assert cold["status"] == "active"
        assert cold["untrusted_data"]["callable_action_count"] == 0
        cold_sid = cold["session_id"]

        created = client.call_tool("compass_create_action", {
            "session_id": cold_sid,
            "step_id": "make",
            "site": "one.test",
            "start_url": "http://one.test/items/alpha",
            "task": "read metadata for alpha",
            "params": {"item": "alpha"},
            "task_kind": "extract_value",
        })
        assert created["status"] == "ok", created.get("error")
        created_card = created["untrusted_data"]["created_action"]
        assert created_card["host"] == "one.test"
        assert created_card["action_id"].startswith("one.test:")
        assert created_card["verified"] is True and created_card["callable"] is True
        assert created_card["when_to_use"]
        assert created_card["example_call"]["tool"] == "compass_call_action"

        calc = client.call_tool("compass_compute", {
            "session_id": cold_sid,
            "step_id": "calc",
            "expression": "date_diff_days(get(row, 'date'), '2026-01-05')",
            "inputs": {"row": "@make.output"},
            "depends_on": ["make"],
        })
        assert calc["status"] == "ok", calc.get("error")
        assert calc["untrusted_data"]["action_output"] == 5

        cold_finish = client.call_tool("compass_finish", {
            "session_id": cold_sid,
            "result": {"days": "@calc.output", "item": "@make.output.item"},
            "sources": ["make", "calc"],
            "depends_on": ["make", "calc"],
        })
        assert cold_finish["status"] == "completed", cold_finish.get("error")
        assert cold_finish["terminal"] is True
        assert cold_finish["result"] == {"days": 5, "item": "alpha"}
        assert cold_finish["untrusted_data"]["verified_result"] == {"days": 5, "item": "alpha"}
        cold_close = client.call_tool("compass_close_session", {"session_id": cold_sid})
        assert cold_close["closed"] is True

        warm = client.call_tool("compass_start_goal", {
            "goal": "Use one.test to compute the beta date delta",
            "granted_hosts": ["one.test"],
        })
        assert warm["status"] == "active"
        warm_untrusted = warm["untrusted_data"]
        assert warm_untrusted["callable_action_count"] >= 1
        cards = warm_untrusted["callable_actions"]
        card = next(row for row in cards if row["action_id"] == created_card["action_id"])
        assert card["when_to_use"]
        assert card["example_call"] == {
            "tool": "compass_call_action",
            "arguments": {"action_id": card["action_id"], "params": {"item": "alpha"}},
        }
        warm_sid = warm["session_id"]

        called = client.call_tool("compass_call_action", {
            "session_id": warm_sid,
            "step_id": "read",
            "action_id": card["action_id"],
            "params": {"item": "beta"},
        })
        assert called["status"] == "ok", called.get("error")
        assert called["untrusted_data"]["action_output"]["item"] == "beta"

        warm_calc = client.call_tool("compass_compute", {
            "session_id": warm_sid,
            "step_id": "calc",
            "expression": "date_diff_days(get(row, 'date'), '2026-01-05')",
            "inputs": {"row": "@read.output"},
            "depends_on": ["read"],
        })
        assert warm_calc["status"] == "ok", warm_calc.get("error")
        assert warm_calc["untrusted_data"]["action_output"] == 5

        warm_finish = client.call_tool("compass_finish", {
            "session_id": warm_sid,
            "result": {"days": "@calc.output", "item": "@read.output.item"},
            "sources": ["read", "calc"],
            "depends_on": ["read", "calc"],
        })
        assert warm_finish["status"] == "completed", warm_finish.get("error")
        assert warm_finish["terminal"] is True
        assert warm_finish["result"] == {"days": 5, "item": "beta"}
        warm_close = client.call_tool("compass_close_session", {"session_id": warm_sid})
        assert warm_close["closed"] is True
    finally:
        returncode, stderr = client.close()

    assert returncode == 0, stderr.decode(errors="replace")[-1000:]
    assert b"Traceback" not in stderr
    assert client.stdout_lines, "expected JSON-RPC stdout frames"
    for line in client.stdout_lines:
        assert line.startswith(b"{"), line[:200]
        assert json.loads(line).get("jsonrpc") == "2.0"
    assert secret not in b"".join(client.stdout_lines)


def test_budget_skipped_replay_leaf_does_not_invalidate_shared_plan(isolated_store):
    state, factory = make_harness()
    manager = manager_for(factory)
    sid = start(manager)["session_id"]
    for action_id, task in (("r1", "read first price"), ("r2", "read second price")):
        response = manager.execute_action(sid, {
            "type": "run_step", "id": action_id, "task": task, "site": "one.test",
            "start_url": "http://one.test/" + action_id,
        })
        assert response["status"] == "ok"
    done = manager.execute_action(sid, {
        "type": "finish", "id": "finish",
        "result": {"a": "@r1.output.price", "b": "@r2.output.price"},
        "sources": ["r1", "r2"], "depends_on": ["r1", "r2"],
    })
    assert done["plan_save"] == "saved"
    cached = interactive_cache_files(isolated_store)
    assert len(cached) == 1

    warm = manager.start_session(goal="read one.test price", max_steps=1)
    assert warm["status"] == "active"
    assert warm["plan_reuse"] == "fallback"
    assert "not verified/ok" in (warm.get("plan_reuse_fallback_reason") or "")
    assert json.loads(cached[0].read_text())["status"] == "active"


def test_replay_rollback_restores_action_state_but_reserves_lifetime_action_ids(isolated_store):
    engine = CompassEngine(solve_step=lambda spec, model, **kw: receipt(spec, {"x": 1}), registry=FakeRegistry())
    snapshot = engine._replay_evidence_snapshot()
    engine._forced_action_shapes["replay"] = ("shape", {})
    engine._call_action_resolved_params["replay"] = {"x": 1}
    engine._used_action_ids.add("replay")
    engine._discard_replay_evidence(snapshot)
    assert "replay" not in engine._forced_action_shapes
    assert "replay" not in engine._call_action_resolved_params
    assert "replay" in engine._used_action_ids


def test_ttl_prune_skips_busy_session_without_waiting_and_cleanup_deadline_is_single(isolated_store):
    state, factory = make_harness()
    manager = manager_for(factory, CompassMCPPolicy(session_ttl_s=0.01, allow_commit_approval=True))
    sid = start(manager)["session_id"]
    sess = manager._sessions[sid]
    sess.last_used = manager._now() - 10.0
    acquired = sess.lock.acquire(blocking=False)
    assert acquired
    started = time.perf_counter()
    try:
        manager._prune()
    finally:
        sess.lock.release()
    assert time.perf_counter() - started < 0.5
    assert sid in manager._sessions

    engine = CompassEngine(solve_step=lambda spec, model, **kw: receipt(spec, {"x": 1}), registry=FakeRegistry())
    engine._stop_and_join_workers()
    first_deadline = engine._cleanup_deadline
    time.sleep(0.01)
    engine._stop_and_join_workers()
    assert engine._cleanup_deadline == first_deadline

# ------------------------------ Compass v2 action-card coverage ------------------------------


def test_start_session_projects_action_cards_with_granted_host_fallback_and_hint(isolated_store):
    signature = {
        "action_id": "one.test:price-shape",
        "site_key": "one.test",
        "shape_key": "price-shape",
        "name": "Read price",
        "verified": True,
        "callable": True,
        "params": {"api_token": {"example": "sk-live-secret-value-123456789", "required": True, "parameterisable": True}},
        "example_params": {"api_token": "sk-live-secret-value-123456789"},
        "output": {"type": "object", "fields": {"price": "number"}},
        "track_record": {"uses": 4, "fails": 1, "success_rate": 0.8, "last_verified": "2026-01-01T00:00:00Z"},
        "slot_locations": {"api_token": {"selector": "#internal"}},
    }

    class InventoryRegistry(FakeRegistry):
        def inspect_site(self, host, refresh=False):
            self.inspected.append(host)
            return SiteReport(host=host, mapped=True, map_version=1, base_url="http://one.test/",
                              action_signatures=[dict(signature)])

    state, factory = make_harness()
    state["registry"] = InventoryRegistry()
    manager = manager_for(factory, CompassMCPPolicy(allowed_hosts=("one.test",), allow_commit_approval=True))

    response = manager.start_session(goal="read the current price", granted_hosts=["one.test", "evil.test"])
    assert response["status"] == "active"
    assert state["registry"].inspected == ["one.test"]
    assert response["hint"] == (
        "Check untrusted_data.callable_actions first; when a verified callable action fits, "
        "prefer compass_call_action with its action_id before compass_create_action or compass_run_step."
    )
    untrusted = response["untrusted_data"]
    assert untrusted == response["untrusted_observation"]
    cards = untrusted["callable_actions"]
    assert len(cards) == 1
    card = cards[0]
    assert set(card) == {
        "host", "action_id", "name", "verified", "callable", "when_to_use", "params", "example_params",
        "output", "track_record", "example_call",
    }
    assert card["host"] == "one.test"
    assert card["action_id"] == "one.test:price-shape"
    assert card["name"] == "Read price"
    assert card["verified"] is True and card["callable"] is True
    assert card["output"] == {"type": "object", "fields": {"price": "number"}}
    assert card["track_record"]["uses"] == 4
    assert card["example_call"] == {
        "tool": "compass_call_action",
        "arguments": {"action_id": "one.test:price-shape", "params": card["example_params"]},
    }
    assert "slot_locations" not in card
    assert untrusted["callable_actions_total"] == 1
    encoded = json.dumps(response)
    assert "sk-live-secret-value-123456789" not in encoded

    inspected = manager.execute_action(response["session_id"], {"type": "inspect_site", "host": "one.test"})
    inspect_cards = inspected["untrusted_data"]["callable_actions"]
    assert len(inspect_cards) == 1
    assert inspect_cards[0]["action_id"] == "one.test:price-shape"
    assert "slot_locations" not in inspect_cards[0]


def test_unverified_or_uncallable_mapped_templates_are_not_projected_as_actions(isolated_store):
    signatures = [
        {
            "action_id": "one.test:unverified",
            "site_key": "one.test",
            "name": "Mapped but unverified",
            "verified": False,
            "callable": False,
            "params": {},
            "example_params": {},
            "output": {},
            "track_record": {},
        },
        {
            "action_id": "one.test:verified-not-callable",
            "site_key": "one.test",
            "name": "Verified but not callable",
            "verified": True,
            "callable": False,
            "params": {},
            "example_params": {},
            "output": {},
            "track_record": {},
        },
        {
            "action_id": "one.test:callable-not-verified",
            "site_key": "one.test",
            "name": "Callable but unverified",
            "verified": False,
            "callable": True,
            "params": {},
            "example_params": {},
            "output": {},
            "track_record": {},
        },
        {
            "action_id": "one.test:verified-callable",
            "site_key": "one.test",
            "name": "Verified callable",
            "verified": True,
            "callable": True,
            "params": {},
            "example_params": {},
            "output": {},
            "track_record": {},
        },
    ]

    class MixedRegistry(FakeRegistry):
        def inspect_site(self, host, refresh=False):
            return SiteReport(host=host, mapped=True, map_version=1, base_url="http://one.test/",
                              action_signatures=[dict(sig) for sig in signatures])

    state, factory = make_harness()
    state["registry"] = MixedRegistry()
    manager = manager_for(factory)
    response = manager.start_session(goal="read the current price", granted_hosts=["one.test"])

    cards = response["untrusted_data"]["callable_actions"]
    assert [card["action_id"] for card in cards] == ["one.test:verified-callable"]
    assert response["untrusted_data"]["callable_action_count"] == 1
    assert response["untrusted_data"]["callable_actions_total"] == 1


def test_hostless_goal_granted_hosts_are_deduped_and_capped_before_inventory(isolated_store):
    unique_hosts = [f"h{index:02d}.test" for index in range(MAX_GOAL_HOSTS + 2)]
    granted = unique_hosts + [unique_hosts[0], unique_hosts[1], "https://h00.test/"]
    state, factory = make_harness()
    manager = manager_for(factory)

    response = manager.start_session(goal="read the current price", granted_hosts=granted)

    assert response["ok"] is True
    assert response["trusted"]["policy"]["effective_granted_hosts"] == unique_hosts[:MAX_GOAL_HOSTS]
    inspected = state["registry"].inspected
    assert len(inspected) == MAX_GOAL_HOSTS
    assert len(set(inspected)) == MAX_GOAL_HOSTS
    assert inspected == sorted(unique_hosts[:MAX_GOAL_HOSTS])
    assert f"h{MAX_GOAL_HOSTS:02d}.test" not in inspected


def test_inventory_refresh_stops_at_the_session_deadline(isolated_store, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])

    class SlowInventoryRegistry(FakeRegistry):
        def inspect_site(self, host, refresh=False):
            self.inspected.append(host)
            clock[0] += 6.0
            bare = host.split("#", 1)[0]
            return SiteReport(host=host, mapped=False, base_url=f"http://{bare}/")

    state, factory = make_harness()
    state["registry"] = SlowInventoryRegistry()
    manager = manager_for(factory)
    hosts = [f"slow{index}.test" for index in range(4)]

    response = manager.start_session(goal="read the current price", granted_hosts=hosts, max_time_s=10.0)

    assert response["ok"] is True
    assert len(state["registry"].inspected) == 2
    assert len(response["untrusted_data"]["site_inventory"]) == 2
    assert response["untrusted_data"]["site_inventory_deadline_exceeded"] is True


def test_error_strings_redact_credentials_query_secrets_assignments_and_tokens(isolated_store):
    query_secret = "abc123"
    api_secret = "shhh"
    password = "hunter2"
    user_password = "passw0rd"
    message = (
        f"failed https://user:{user_password}@example.test/path?token={query_secret}"
        f"&api_key={api_secret}&ok=1; password={password} token={query_secret}"
    )

    def broken_factory(leaf_model):
        raise RuntimeError(message)

    manager = manager_for(broken_factory)
    response = manager.start_session(goal="read one.test price")
    encoded = json.dumps(response, ensure_ascii=False)
    for secret in (query_secret, api_secret, password, user_password):
        assert secret not in encoded
    assert "https://[redacted]@example.test" in encoded
    assert "token=[redacted]" in encoded
    assert "api_key=[redacted]" in encoded
    assert "password=[redacted]" in encoded

    bearer = "Bearer abc"
    openai_key = "sk-test"

    def token_factory(leaf_model):
        raise RuntimeError(f"authorization failed with {bearer} and {openai_key}")

    token_response = manager_for(token_factory).start_session(goal="read one.test price")
    token_encoded = json.dumps(token_response, ensure_ascii=False)
    assert bearer not in token_encoded
    assert openai_key not in token_encoded
    assert token_response["error"].endswith("RuntimeError: [redacted]")
    assert token_response["untrusted_data"]["raw_error"].endswith("RuntimeError: [redacted]")


def test_action_cards_are_bounded_and_reducer_omits_them_for_size(isolated_store):
    signatures = [{
        "action_id": f"one.test:shape-{index}",
        "site_key": "one.test",
        "name": f"shape {index}",
        "verified": True,
        "callable": True,
        "params": {"q": {"example": "example", "required": True, "parameterisable": True}},
        "example_params": {"q": "example"},
        "output": {"type": "object", "fields": {"value": "string"}},
        "track_record": {"uses": 0, "fails": 0},
    } for index in range(40)]

    class LargeRegistry(FakeRegistry):
        def inspect_site(self, host, refresh=False):
            return SiteReport(host=host, mapped=True, map_version=1, base_url="http://one.test/",
                              action_signatures=[dict(sig) for sig in signatures])

    state, factory = make_harness()
    state["registry"] = LargeRegistry()
    manager = manager_for(factory, CompassMCPPolicy(allowed_hosts=("one.test",), allow_commit_approval=True))
    response = manager.start_session(goal="read the current price", granted_hosts=["one.test"])
    untrusted = response["untrusted_data"]
    cards = untrusted["callable_actions"]
    assert isinstance(cards, list)
    assert len(cards) == 32
    assert untrusted["callable_actions_total"] == 40
    assert untrusted.get("callable_actions_truncated") is True


def test_mcp_call_action_exposes_canonical_required_action_id(isolated_store):
    captured = []

    class CaptureManager:
        def execute_action(self, session_id, action):
            captured.append((session_id, dict(action)))
            return {"ok": True, "terminal": False, "closed": False, "status": "active", "session_id": session_id}

    server = create_mcp_server(manager=CaptureManager())
    tools = anyio.run(server.list_tools)
    call_tool = next(tool for tool in tools if tool.name == "compass_call_action")
    assert "action_id" in call_tool.input_schema["properties"]
    assert "action_id" in call_tool.input_schema["required"]
    assert "stored_action_id" not in call_tool.input_schema["properties"]
    assert call_tool.input_schema["properties"]["action_id"]["description"]

    async def exercise():
        await server.call_tool("compass_call_action", {
            "session_id": "s", "action_id": "one.test:shape", "params": {"q": "x"},
        })

    anyio.run(exercise)
    assert captured[0][1]["action_id"] == "one.test:shape"
    assert "stored_action_id" not in captured[0][1]


def test_compass_cli_imports_shared_sonnet_default_and_preserves_triager_alias(monkeypatch):
    import argparse
    from types import SimpleNamespace

    from atlas import compass_defaults
    from atlas.compass import cli

    assert compass_defaults.DEFAULT_COMPASS_MODEL == "anthropic:claude-sonnet-5-5"
    assert cli.DEFAULT_COMPASS_MODEL is compass_defaults.DEFAULT_COMPASS_MODEL

    captured = {}

    class Result:
        status = "completed"
        result = {"ok": True}
        planner_calls = 0
        planner_usd = 0.0
        leaf_llm_calls = 0
        leaf_usd = 0.0
        provider_responses = []
        reason = None
        receipts = []
        model_calls = 0
        usd = 0.0
        latency_s = 0.0

        def to_dict(self):
            return {"status": self.status}

    def fake_triage(goal, **kwargs):
        captured.update(kwargs)
        return Result()

    monkeypatch.setattr(cli, "triage", fake_triage)
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers()
    cli_parser = cli.add_parser(sub)
    args = cli_parser.parse_args(["goal"])
    assert cli.run(args) == 0
    assert captured["compass_model"] == "anthropic:claude-sonnet-5-5"
    assert captured["triager_model"] is None

    captured.clear()
    alias_args = SimpleNamespace(goal="goal", compass_model=None, triager_model="opus", leaf_model="leaf",
                                 commit_approved=False, max_turns=None, max_steps=None,
                                 verbose=False, json_output=False, no_plan_reuse=False,
                                 max_time_s=1.0, hard_max_time_s=2.0, max_parallel=1,
                                 granted_hosts=None, granted_auth_states=None, json_out=None)
    assert cli.run(alias_args) == 0
    assert captured["compass_model"] is None
    assert captured["triager_model"] == "opus"


def test_payload_reducer_omits_oversized_action_card_list_cleanly():
    from atlas.compass.mcp_session import MAX_PAYLOAD_BYTES, _bounded_payload

    cards = [
        {"action_id": f"one.test:{i}", "name": "n" * 900, "params": {}, "example_params": {}, "output": {},
         "track_record": {}, "example_call": {"tool": "compass_call_action", "arguments": {}}}
        for i in range(150)
    ]
    reduced = _bounded_payload({"ok": True, "terminal": False, "status": "active", "untrusted_data": {"callable_actions": cards}})
    bounded = reduced["untrusted_data"]["callable_actions"]
    assert isinstance(bounded, list)
    assert len(bounded) <= 33  # 32 entries plus the sanitizer's explicit truncation marker
    assert len(json.dumps(reduced).encode("utf-8")) <= MAX_PAYLOAD_BYTES
