import threading
import time

import pytest

from atlas.contract import ExecutionReceipt
from atlas.compass import GoalSpec, CompassEngine, triage
from atlas.compass.models import receipt_public_dict
from atlas.compass.site_registry import SiteReport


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
    state = {"i": 0, "prompts": [], "timeouts": []}

    def complete(model, system, prompt, json_schema=None, timeout_s=180):
        state["prompts"].append(prompt)
        state["timeouts"].append(timeout_s)
        idx = min(state["i"], len(responses) - 1)
        state["i"] += 1
        return {"json": responses[idx], "text": "", "usd": 0.0, "latency_s": 0.0}

    complete.state = state
    return complete


def test_unrelated_verified_receipt_does_not_ground_literal_finish():
    plan = {"actions": [
        {"type": "run_step", "id": "read", "task": "read a fact", "site": "one.test",
         "start_url": "http://one.test/"},
        {"type": "finish", "id": "done", "result": {"answer": "copied literal"},
         "depends_on": ["read"], "sources": ["read"]},
    ]}
    result = triage("answer", complete=planner([plan]), solve_step=lambda s, m, **k: receipt(s, {"x": 1}))
    assert result.status == "abstained"
    assert "literal or ungrounded" in result.reason


def test_constant_only_compute_is_not_answer_provenance():
    plan = {"actions": [
        {"type": "run_step", "id": "read", "task": "read a fact", "site": "one.test",
         "start_url": "http://one.test/"},
        {"type": "compute", "id": "calc", "expression": "40 + 2", "inputs": {}, "depends_on": ["read"]},
        {"type": "finish", "id": "done", "result": {"answer": "@calc"}, "depends_on": ["calc"]},
    ]}
    result = triage("answer", complete=planner([plan]), solve_step=lambda s, m, **k: receipt(s, {"x": 1}))
    assert result.status == "abstained"
    assert "literal or ungrounded" in result.reason


def test_reused_engine_resets_evidence_and_never_inherits_commit_approval():
    plan = {"actions": [
        {"type": "run_step", "id": "commit", "task": "submit the payment and complete the purchase",
         "site": "shop.test", "start_url": "http://shop.test/", "task_kind": "mutate",
         "effect_class": "external_commit"},
        {"type": "finish", "id": "done", "result": {"done": "@commit.output"},
         "depends_on": ["commit"], "sources": ["commit"]},
    ]}
    calls = []

    def solve(spec, model, **kwargs):
        calls.append(spec)
        return receipt(spec, True)

    engine = CompassEngine(complete=planner([plan, plan]), solve_step=solve)
    first = engine.run(GoalSpec("submit the payment and complete the purchase", commit_approved=True,
                                granted_hosts=["shop.test"]))
    assert first.status == "completed"
    assert len(first.receipts) == 1

    second = engine.run(GoalSpec("continue a neutral workflow", commit_approved=False,
                                 granted_hosts=["shop.test"]))
    assert second.status == "approval_required"
    assert second.receipts == []
    assert len(calls) == 1, "the second goal must not inherit the first goal's approval"
    assert second.planner_calls == 1, "planner metrics are per run, not cumulative"


def test_commit_approved_requires_real_bool():
    with pytest.raises(TypeError):
        GoalSpec("x", commit_approved="false")
    with pytest.raises(TypeError):
        triage("x", commit_approved="false", complete=planner([{"actions": []}]), solve_step=None)
    with pytest.raises(TypeError):
        CompassEngine(commit_approved="false", complete=lambda *a, **k: None, solve_step=lambda *a, **k: None)


def test_planner_cannot_enable_leaf_mutation_retry_and_typeerror_does_not_retry_leaf():
    calls = []

    def solve(spec, model, **kwargs):
        calls.append(spec)
        raise TypeError("leaf itself failed")

    retry_plan = {"actions": [{"type": "run_step", "id": "mut", "task": "set a preference",
                               "site": "one.test", "start_url": "http://one.test/", "task_kind": "mutate",
                               "effect_class": "session_write", "allow_mutation_retry": True}]}
    result = triage("change state", complete=planner([retry_plan]), solve_step=solve, granted_hosts=["one.test"])
    assert result.status == "abstained"
    assert result.reason == "no progress"
    assert [s.id for s in calls].count("mut") == 1
    assert len(calls) == 2 and "reread" in calls[1].id, "the second call is the separate observation, not a retry"
    assert calls[0].allow_mutation_retry is False


def test_failed_write_invalidates_batch_writes_and_unlocks_only_after_verified_reread_new_turn():
    first = {"actions": [
        {"type": "run_step", "id": "mut", "task": "set quantity to 2", "site": "shop.test",
         "start_url": "http://shop.test/cart", "task_kind": "mutate", "effect_class": "session_write",
         "session": "cart"},
        {"type": "run_step", "id": "other", "task": "set shipping option", "site": "shop.test",
         "start_url": "http://shop.test/cart", "task_kind": "mutate", "effect_class": "session_write",
         "session": "cart"},
    ]}
    second = {"actions": [
        {"type": "run_step", "id": "other2", "task": "set shipping option", "site": "shop.test",
         "start_url": "http://shop.test/cart", "task_kind": "mutate", "effect_class": "session_write",
         "session": "cart"},
        {"type": "abstain", "id": "stop", "result": {"found": False}, "reason": "done testing"},
    ]}
    calls = []

    def solve(spec, model, **kwargs):
        calls.append(spec)
        if spec.id == "mut":
            return receipt(spec, status="failed", verified=False, errors=["write failed"])
        if "reread" in spec.id:
            return receipt(spec, {"state": "quantity unchanged"}, actions=[])
        return receipt(spec, {"done": True}, actions=[{"type": "fill"}])

    result = triage("change cart", complete=planner([first, second]), solve_step=solve, max_turns=3,
                    granted_hosts=["shop.test"])
    assert result.status in ("abstained", "not_found")
    ids = [s.id for s in calls]
    assert ids[0] == "mut"
    assert "reread" in ids[1]
    assert ids[2] == "other2", "the same-batch write was skipped, then unlocked by verified reread + new turn"
    other = next(t for t in result.traces if t["action_id"] == "other")
    assert other["status"] == "skipped" and "write locked" in other["error"]


def test_leaf_provider_model_pair_is_validated_and_billing_recorded():
    with pytest.raises(ValueError):
        CompassEngine(leaf_model="claude:gpt-6.1-sol", complete=lambda *a, **k: None,
                      solve_step=lambda *a, **k: None)
    with pytest.raises(ValueError):
        CompassEngine(leaf_model="openai:not-a-priced-model", complete=lambda *a, **k: None,
                      solve_step=lambda *a, **k: None)
    engine = CompassEngine(leaf_model="claude:claude-opus-5-5", complete=lambda *a, **k: None,
                           solve_step=lambda *a, **k: None)
    assert engine.leaf_model_name == "claude-opus"
    assert engine.leaf_provider == "claude"
    assert engine.leaf_billing_mode == "subscription"

    plan = {"actions": [
        {"type": "run_step", "id": "read", "task": "read", "site": "one.test", "start_url": "http://one.test/"},
        {"type": "finish", "id": "done", "result": {"x": "@read.output"}, "depends_on": ["read"]},
    ]}
    result = triage("read", complete=planner([plan]), solve_step=lambda s, m, **k: receipt(s, "x"))
    assert result.leaf_provider == "openai"
    assert result.leaf_billing_mode == "api"


def test_receipt_network_fields_are_safety_only_and_separate_from_navigation():
    class Spec:
        id = "x"
        site = "one.test"
        task_kind = "extract_value"
        effect_class = "read_only"
        start_url = "http://one.test/"
        session_id = None

    r = receipt(Spec(), "abc", evidence={
        "requests": [{"method": "POST", "url": "https://one.test/api/submit"}, "https://one.test/img.png"],
        "redirect_chain": [{"url": "https://one.test/redirect"}, "https://one.test/final"],
    })
    d = receipt_public_dict(r)
    assert d["visited_urls"] == ["http://one.test/"]
    assert d["requests"] == [{"method": "POST", "url": "https://one.test/api/submit"}, "https://one.test/img.png"]
    assert d["redirect_chain"] == ["https://one.test/redirect", "https://one.test/final"]
    assert "https://one.test/api/submit" in d["network_urls"]
    assert all("api/submit" not in u for u in d["visited_urls"])


def test_ungranted_auth_state_and_out_of_scope_mapping_are_blocked_before_execution():
    auth_plan = {"actions": [{"type": "run_step", "id": "read", "task": "read private data",
                              "site": "one.test", "start_url": "http://one.test/", "auth_state": "signedin"}]}
    calls = []
    result = triage("read", complete=planner([auth_plan]), solve_step=lambda s, m, **k: calls.append(s), max_turns=1)
    assert calls == []
    assert result.traces[0]["status"] == "blocked_policy"
    assert "auth_state" in result.traces[0]["error"]

    class FakeRegistry:
        def __init__(self):
            self.ensured = []

        def inspect_site(self, host, refresh=False):
            return SiteReport(host=host, mapped=False, base_url=f"http://{host}/")

        def ensure_map(self, host, start_url=None, stale=False):
            self.ensured.append(host)
            return {"site": host}, {"mapped": True}

    registry = FakeRegistry()
    map_plan = {"actions": [{"type": "ensure_map", "id": "map", "host": "two.test"}]}
    result = triage("map", complete=planner([map_plan]), solve_step=lambda s, m, **k: None,
                    registry=registry, max_turns=1, granted_hosts=["one.test"])
    assert registry.ensured == []
    assert "outside" in result.traces[0]["error"] or "scope" in result.traces[0]["error"]


def test_granted_auth_state_may_execute():
    plan = {"actions": [
        {"type": "run_step", "id": "read", "task": "read private data", "site": "one.test",
         "start_url": "http://one.test/", "auth_state": "signedin"},
        {"type": "finish", "id": "done", "result": {"x": "@read.output"}, "depends_on": ["read"]},
    ]}
    specs = []

    def solve(spec, model, **kwargs):
        specs.append(spec)
        return receipt(spec, "x")

    result = triage("read", complete=planner([plan]), solve_step=solve, granted_auth_states=["signedin"])
    assert result.status == "completed"
    assert specs[0].auth_state == "signedin"


def test_deadline_is_monotonic_and_terminal_after_expiry_is_timeout_not_completed():
    terminal_plan = {"actions": [{"type": "finish", "id": "done", "result": {"x": 1}}]}

    def slow_complete(model, system, prompt, json_schema=None, timeout_s=180):
        assert timeout_s <= 0.03
        time.sleep(0.04)
        return {"json": terminal_plan, "text": "", "usd": 0.0, "latency_s": 0.04}

    result = triage("answer", complete=slow_complete, solve_step=lambda s, m, **k: receipt(s, 1),
                    max_time_s=0.03)
    assert result.status == "timeout"
    assert result.result is None


def test_leaf_wait_uses_remaining_deadline_and_never_returns_success():
    plan = {"actions": [{"type": "run_step", "id": "read", "task": "read", "site": "one.test",
                         "start_url": "http://one.test/"}]}

    def slow_solve(spec, model, **kwargs):
        time.sleep(0.06)
        return receipt(spec, "too late")

    result = triage("read", complete=planner([plan]), solve_step=slow_solve, max_time_s=0.02)
    assert result.status == "timeout"
    assert result.result is None


def test_duplicate_verified_read_is_reused_and_shown_to_planner():
    first = {"actions": [{"type": "run_step", "id": "read", "task": "read the value", "site": "one.test",
                          "start_url": "http://one.test/"}]}
    second = {"actions": [
        {"type": "run_step", "id": "read-again", "task": "read the value", "site": "one.test",
         "start_url": "http://one.test/"},
        {"type": "finish", "id": "done", "result": {"x": "@read-again.output"},
         "depends_on": ["read-again"]},
    ]}
    calls = []

    def solve(spec, model, **kwargs):
        calls.append(spec)
        return receipt(spec, {"value": 7})

    complete = planner([first, second])
    result = triage("read", complete=complete, solve_step=solve, max_turns=3)
    assert result.status == "completed"
    assert len(calls) == 1
    reused = next(t for t in result.traces if t["action_id"] == "read-again")
    assert reused["reused"] is True
    assert "already_verified_facts" in complete.state["prompts"][1]
    assert '"value": 7' in complete.state["prompts"][1]


def test_abstain_reason_is_fed_back_verbatim_and_exact_repeat_is_refused():
    reason = "leaf abstained verbatim: output schema missing required simple fields"
    first = {"actions": [{"type": "run_step", "id": "read", "task": "read several fields", "site": "one.test",
                          "start_url": "http://one.test/"}]}
    second = {"actions": [{"type": "run_step", "id": "repeat", "task": "read several fields", "site": "one.test",
                           "start_url": "http://one.test/"}]}
    third = {"actions": [{"type": "abstain", "id": "stop", "result": {"found": False}, "reason": "not found"}]}
    calls = []

    def solve(spec, model, **kwargs):
        calls.append(spec)
        return receipt(spec, status="abstained", verified=False, errors=[reason])

    complete = planner([first, second, third])
    result = triage("read", complete=complete, solve_step=solve, max_turns=4)
    assert result.status == "abstained"
    assert result.result is None
    assert len(calls) == 1
    assert reason in complete.state["prompts"][1]
    repeat = next(t for t in result.traces if t["action_id"] == "repeat")
    assert repeat["status"] == "skipped"
    assert "materially change" in repeat["error"]


def test_failed_interactive_close_retains_handle_and_raises():
    engine = CompassEngine(complete=planner([{"actions": []}]), solve_step=lambda s, m, **k: receipt(s))

    class FalseClose:
        def __init__(self):
            self.calls = 0
        def close(self):
            self.calls += 1
            return False

    handle = FalseClose()
    engine._sessions["leaf"] = (handle, "sid")
    engine._interactive_state = {"closed": False, "terminal_result": object()}
    with pytest.raises(RuntimeError, match="disposal unproven"):
        engine.close_interactive()
    assert engine._sessions["leaf"] == (handle, "sid")
    with pytest.raises(RuntimeError, match="disposal unproven"):
        engine.close_interactive()
    assert handle.calls == 2


def test_concurrent_close_in_progress_does_not_wait_past_cleanup_deadline():
    import threading
    engine = CompassEngine(complete=planner([{"actions": []}]), solve_step=lambda s, m, **k: receipt(s))
    started = threading.Event()
    release = threading.Event()

    class BlockingClose:
        def close(self):
            started.set()
            release.wait(2.0)
            return True

    handle = BlockingClose()
    engine._sessions["leaf"] = (handle, "sid")
    closer = threading.Thread(target=lambda: engine._close_sessions())
    closer.start()
    assert started.wait(1.0)
    start = time.monotonic()
    assert engine._close_sessions() == 1
    assert time.monotonic() - start < 0.5
    release.set()
    closer.join(1.0)
    assert not closer.is_alive()
    assert "leaf" not in engine._sessions


def test_cleanup_does_not_synchronously_close_extra_sessions_while_close_owned_elsewhere():
    engine = object.__new__(CompassEngine)
    engine._inflight = []
    class FastHandle:
        def __init__(self):
            self.close_calls = 0
        def close(self):
            self.close_calls += 1
            return True

    fast = FastHandle()
    engine._sessions = {"a": (object(), "sid-a"), "b": (fast, "sid-b")}
    engine._session_close_guard = threading.Lock()
    engine._session_close_inprogress = {"a"}
    engine._stop_and_join_workers = lambda: 0
    shutdowns = []
    engine._shutdown_pool = lambda *, wait: shutdowns.append(wait)

    started = time.perf_counter()
    unjoined = engine._cleanup_execution_state(None)
    elapsed = time.perf_counter() - started

    assert unjoined == 0
    assert elapsed < 0.05
    assert "a" in engine._sessions
    deadline = time.perf_counter() + 0.5
    while "b" in engine._sessions and time.perf_counter() < deadline:
        time.sleep(0.005)
    assert "b" not in engine._sessions
    assert fast.close_calls == 1
    assert shutdowns == [True]
