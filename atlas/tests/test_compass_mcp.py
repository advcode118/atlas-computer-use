"""Offline tests for the hardened Compass MCP session manager and MCP tool surface."""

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
            "compass_start_session", "compass_inspect_site", "compass_ensure_map",
            "compass_call_action", "compass_create_action", "compass_run_step",
            "compass_compute", "compass_finish", "compass_abstain",
            "compass_session_status", "compass_close_session",
        }
        assert names == expected
        started = await server.call_tool("compass_start_session", {"goal": "read one.test price"})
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
        status = await server.call_tool("compass_session_status", {"session_id": sid})
        assert status.structured_content["budgets"]["steps_used"] == 1
        closed = await server.call_tool("compass_close_session", {"session_id": sid})
        assert closed.structured_content["closed"] is True
        assert closed.structured_content["status"] == "completed"

    anyio.run(exercise)
