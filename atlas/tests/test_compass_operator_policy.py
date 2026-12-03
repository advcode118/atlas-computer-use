import json
from pathlib import Path

import pytest

from atlas import store
from atlas.compass import plan_cache
from atlas.compass.engine import CompassEngine, operator_host_allowed
from atlas.compass.models import GoalSpec
from atlas.compass.site_registry import SiteReport
from atlas.contract import ExecutionReceipt, infer_output_type


@pytest.fixture(autouse=True)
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


def planner(responses):
    state = {"i": 0, "calls": 0}

    def complete(model, system, prompt, json_schema=None, timeout_s=180):
        state["calls"] += 1
        response = responses[min(state["i"], len(responses) - 1)]
        state["i"] += 1
        return {"json": response, "text": "", "usd": 0.0, "latency_s": 0.0, "attempts": 1}

    complete.state = state
    return complete


def receipt(spec, output="answer", *, evidence=None, final_url=None, status="ok", verified=True):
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
        final_url=spec.start_url if final_url is None else final_url,
        final_text=str(value or ""),
        session_id=spec.session_id,
        errors=[] if status == "ok" else ["leaf failed"],
        evidence=dict(evidence),
        llm_calls=0.0,
        usd=0.0,
    )


def make_engine_with_complete(complete, solve, **kwargs):
    return CompassEngine(
        complete=complete,
        solve_step=solve,
        registry=FakeRegistry(),
        session_factory=lambda *args, **kw: object(),
        close_session=lambda *args, **kw: None,
        **kwargs,
    )


def make_engine(responses, solve, **kwargs):
    return make_engine_with_complete(planner(responses), solve, **kwargs)


def constructor_engine(hosts):
    return make_engine([], lambda spec, model, **kwargs: receipt(spec), operator_allowed_hosts=hosts)


def read_plan(host, *, action_id="read", finish_id="done", start_url=None):
    url = start_url or f"http://{host}/"
    return {"actions": [
        {"type": "run_step", "id": action_id, "task": "read answer", "site": host, "start_url": url},
        {"type": "finish", "id": finish_id, "result": {"answer": f"@{action_id}.output"},
         "depends_on": [action_id], "sources": [action_id]},
    ]}


def abstain_plan(reason="blocked by operator policy"):
    return {"actions": [{"type": "abstain", "id": "stop", "reason": reason}]}


def run_single_leaf(host, operator_hosts, *, start_url=None, solve_hook=None):
    calls = []

    def solve(spec, model, **kwargs):
        calls.append((spec, kwargs))
        if solve_hook is not None:
            return solve_hook(spec)
        return receipt(spec)

    responses = [read_plan(host, start_url=start_url), abstain_plan()]
    engine = make_engine(responses, solve, operator_allowed_hosts=operator_hosts)
    result = engine.run(GoalSpec("read answer", plan_reuse=False))
    return result, calls, engine


def cache_files(root):
    cache_dir = Path(root) / "compass-plan-cache"
    return sorted(cache_dir.glob("*.json")) if cache_dir.exists() else []


@pytest.mark.parametrize("value", ["example.com", 123, {"example.com": True}])
def test_constructor_rejects_non_collection_operator_host_values(value):
    with pytest.raises(TypeError, match="iterable of host strings"):
        constructor_engine(value)


@pytest.mark.parametrize("pattern", [
    "",
    "   ",
    "http://*.example.com",
    "*.example.com/path",
    "example.com/path",
    "user@example.com",
    "example.com#member",
    "*.",
    "*",
    "http://example.com:abc",
    "ex ample.com",
])
def test_constructor_rejects_malformed_operator_host_patterns(pattern):
    with pytest.raises(ValueError):
        constructor_engine([pattern])


@pytest.mark.parametrize("value", [123, None])
def test_constructor_rejects_non_string_operator_host_entries(value):
    with pytest.raises(TypeError):
        constructor_engine([value])


def test_constructor_canonicalizes_exact_and_wildcard_operator_hosts():
    engine = constructor_engine([
        "HTTPS://Example.COM:443/anything",
        "example.com.",
        "*.EXAMPLE.com:8443",
        "*.example.com:8443",
        "HTTP://Shop.TEST:8080/path",
    ])

    assert engine._operator_allowed_hosts == ("example.com", "*.example.com:8443", "shop.test:8080")


def test_operator_host_allowed_wildcard_semantics_are_exact():
    allowed = ("*.example.com",)
    cases = {
        "api.example.com": True,
        "deep.api.example.com": True,
        "example.com": False,
        "otherexample.com": False,
        "api.example.com:8443": False,
    }
    for value, expected in cases.items():
        assert operator_host_allowed(value, allowed) is expected

    ported = ("*.example.com:8443",)
    assert operator_host_allowed("api.example.com:8443", ported) is True
    assert operator_host_allowed("api.example.com", ported) is False
    assert operator_host_allowed("example.com:8443", ported) is False


def test_autonomous_leaf_inside_exact_host_envelope_is_allowed():
    result, calls, _engine = run_single_leaf("one.test", ["one.test"])

    assert result.status == "completed"
    assert result.result == {"answer": "answer"}
    assert len(calls) == 1
    spec, kwargs = calls[0]
    assert spec.site == "one.test"
    assert kwargs["allowed_hosts"] == ("one.test",)
    assert [trace["status"] for trace in result.traces] == ["ok", "ok"]


def test_autonomous_leaf_outside_operator_envelope_is_blocked_before_dispatch():
    result, calls, _engine = run_single_leaf("one.test", ["other.test"])

    assert result.status == "abstained"
    assert result.reason == "blocked by operator policy"
    assert result.result is None
    assert result.errors == []
    assert result.receipts == []
    assert calls == []
    blocked = next(trace for trace in result.traces if trace["action_id"] == "read")
    assert blocked["status"] == "blocked_policy"
    assert "one.test" in blocked["error"]
    assert "outside the operator allowed host scope" in blocked["error"]


def test_autonomous_leaf_inside_exact_host_port_envelope_is_allowed():
    result, calls, _engine = run_single_leaf(
        "one.test:8443", ["one.test:8443"], start_url="http://one.test:8443/",
    )

    assert result.status == "completed"
    assert len(calls) == 1
    spec, kwargs = calls[0]
    assert spec.site == "one.test:8443"
    assert spec.start_url == "http://one.test:8443/"
    assert kwargs["allowed_hosts"] == ("one.test:8443",)


def test_autonomous_leaf_with_mismatched_port_is_blocked_before_dispatch():
    result, calls, _engine = run_single_leaf(
        "one.test:444", ["one.test:8443"], start_url="http://one.test:444/",
    )

    assert result.status == "abstained"
    assert calls == []
    blocked = next(trace for trace in result.traces if trace["action_id"] == "read")
    assert blocked["status"] == "blocked_policy"
    assert "one.test:444" in blocked["error"]
    assert "outside the operator allowed host scope" in blocked["error"]


@pytest.mark.parametrize("host,expected_allowed", [
    ("api.example.test", True),
    ("deep.api.example.test", True),
    ("example.test", False),
    ("otherexample.test", False),
])
def test_autonomous_wildcard_envelope_matches_operator_host_allowed(host, expected_allowed):
    patterns = ("*.example.test",)
    assert operator_host_allowed(host, patterns) is expected_allowed

    result, calls, _engine = run_single_leaf(host, patterns)

    assert bool(calls) is expected_allowed
    if expected_allowed:
        assert result.status == "completed"
    else:
        assert result.status == "abstained"
        blocked = next(trace for trace in result.traces if trace["action_id"] == "read")
        assert blocked["status"] == "blocked_policy"
        assert "outside the operator allowed host scope" in blocked["error"]


def test_cached_autonomous_plan_replay_outside_envelope_fails_closed_without_stale(isolated_store, monkeypatch):
    calls = []

    def solve(spec, model, **kwargs):
        calls.append((spec.id, spec.site))
        return receipt(spec)

    cold = make_engine([read_plan("one.test")], solve)
    first = cold.run("get answer")
    assert first.status == "completed"
    files = cache_files(isolated_store)
    assert len(files) == 1
    assert json.loads(files[0].read_text(encoding="utf-8"))["status"] == "active"

    stale_calls = []
    real_mark_stale = plan_cache.mark_stale

    def spy_mark_stale(key, reason, *args, **kwargs):
        stale_calls.append((key, reason))
        return real_mark_stale(key, reason, *args, **kwargs)

    monkeypatch.setattr(plan_cache, "mark_stale", spy_mark_stale)
    calls.clear()
    fallback_plan = read_plan("other.test", action_id="fresh", finish_id="freshdone")
    fallback_planner = planner([fallback_plan])
    warm = make_engine_with_complete(
        fallback_planner, solve, operator_allowed_hosts=["other.test"],
    )
    second = warm.run("get answer")

    assert second.status == "completed"
    assert second.result == {"answer": "answer"}
    assert second.planner_calls == 1
    assert fallback_planner.state["calls"] == 1
    assert second.metadata["plan_reuse"] == "fallback"
    fallback_reason = second.metadata["plan_reuse_fallback_reason"] or ""
    assert "cached plan action rejected by server policy" in fallback_reason
    assert "one.test" in fallback_reason
    assert "outside the operator allowed host scope" in fallback_reason
    assert calls == [("fresh", "other.test")]
    assert not any(action_id.startswith("planreplay") for action_id, _site in calls)
    assert stale_calls == []
    record = json.loads(files[0].read_text(encoding="utf-8"))
    assert record["status"] == "active"
    assert "stale_reason" not in record


def test_autonomous_receipt_redirect_crossing_discards_page_derived_evidence():
    def redirected(spec):
        return receipt(
            spec,
            {"price": 5},
            evidence={
                "requests": [{"method": "GET", "url": spec.start_url}],
                "visited_urls": ["http://evil.test/"],
                "redirect_chain": ["http://one.test/", "http://evil.test/"],
            },
            final_url="http://evil.test/",
        )

    result, calls, engine = run_single_leaf("one.test", ["one.test"], solve_hook=redirected)

    assert len(calls) == 1
    assert result.status == "abstained"
    assert len(result.receipts) == 1
    public = result.receipts[0]
    assert public["status"] == "failed"
    assert public["verified"] is False
    assert public["output"] is None
    assert public["output_type"] == "none"
    assert public["final_url"] is None
    assert public["evidence"] == {}
    assert public["requests"] == []
    assert public["redirect_chain"] == []
    assert public["evidence_status"] == "discarded_not_evidence"
    assert "outside the operator allowed host scope" in public["operator_host_violation"]
    assert engine.values["read"]["output"] is None
    assert engine.values["read"]["grounded"] is False
    discarded = engine.discarded_receipts[-1]
    assert discarded["not_evidence"] is True
    assert discarded["evidence_status"] == "discarded_not_evidence"
    assert "outside the operator allowed host scope" in discarded["discard_reason"]


def test_interactive_session_allowed_hosts_still_apply_without_constructor_cap():
    calls = []

    def solve(spec, model, **kwargs):
        calls.append(spec.id)
        return receipt(spec)

    engine = make_engine([], solve)
    started = engine.start_interactive(
        "read one.test price", replay_cached_plan=False, allowed_hosts=["one.test"],
    )
    assert started["status"] == "active"

    blocked = engine.execute_interactive_action({
        "type": "run_step", "id": "blocked", "task": "read price",
        "site": "evil.test", "start_url": "http://evil.test/",
    })
    assert blocked["ok"] is False
    assert blocked["action_status"] == "blocked_policy"
    assert "outside the operator allowed host scope" in blocked["error"]
    assert calls == []

    allowed = engine.execute_interactive_action({
        "type": "run_step", "id": "read", "task": "read price",
        "site": "one.test", "start_url": "http://one.test/",
    })
    assert allowed["ok"] is True
    assert allowed["status"] == "ok"
    assert allowed["action"]["status"] == "ok"
    assert calls == ["read"]
    engine.close_interactive()


def test_autonomous_run_rejects_invalid_plan_trust_domain_before_planning(isolated_store):
    complete = planner([read_plan("one.test")])
    engine = make_engine_with_complete(complete, lambda spec, model, **kwargs: receipt(spec))

    with pytest.raises(ValueError, match="invalid plan-cache trust domain"):
        engine.run(GoalSpec("read answer"), plan_trust_domain="../bad")

    assert complete.state["calls"] == 0


def test_custom_autonomous_plan_trust_domain_is_isolated_from_default_cache(isolated_store):
    goal = GoalSpec("read answer in the isolated mcp domain")

    def solve(spec, model, **kwargs):
        return receipt(spec)

    first_engine = make_engine([read_plan("one.test")], solve)
    first = first_engine.run(goal, plan_trust_domain="mcp_autonomous_test")
    assert first.status == "completed"
    assert first.metadata["plan_reuse"] == "miss"

    domain_file = isolated_store / "compass-plan-cache" / "mcp_autonomous_test"
    assert domain_file.is_dir()
    assert list(domain_file.glob("*.json"))
    assert not list((isolated_store / "compass-plan-cache").glob("*.json"))

    def forbidden_planner(*args, **kwargs):
        raise AssertionError("planner must not be called on a custom-domain plan hit")

    second_engine = make_engine_with_complete(forbidden_planner, solve)
    second = second_engine.run(goal, plan_trust_domain="mcp_autonomous_test")
    assert second.status == "completed"
    assert second.planner_calls == 0
    assert second.metadata["plan_reuse"] == "hit"

    default_complete = planner([read_plan("one.test")])
    default_engine = make_engine_with_complete(default_complete, solve)
    default = default_engine.run(goal)
    assert default.status == "completed"
    assert default.metadata["plan_reuse"] == "miss"
    assert default_complete.state["calls"] == 1
