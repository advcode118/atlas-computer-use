"""Offline regressions for the round-2 engine review findings (N1-N15, R11)."""
import json
import threading
import time

from atlas import runtime
from atlas.contract import ExecutionReceipt
from atlas.compass import GoalSpec, CompassEngine, triage
from atlas.compass.engine import canonical_site, goal_hosts
from atlas.compass.models import receipt_public_dict


def receipt(spec, output=None, *, status="ok", verified=True, actions=None, errors=None, evidence=None,
            side_effects=None):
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
        side_effects=list(side_effects or []),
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


def read(action_id, host, **extra):
    return {"type": "run_step", "id": action_id, "task": "read the value", "site": host,
            "start_url": f"http://{host}/", **extra}


STOP = {"type": "abstain", "id": "stop", "result": {"found": False}, "reason": "done testing"}


def trace(result, action_id):
    return next(t for t in result.traces if t["action_id"] == action_id)


# ---------------------------------------------------------------- N1


def test_parallel_reads_pass_the_same_scope_auth_and_dedupe_admission():
    first = {"actions": [read("seed", "one.test")]}
    second = {"actions": [
        read("dup", "one.test"),                              # identical verified read: reused, not rerun
        read("auth", "two.test", auth_state="signedin"),     # ungranted auth state
        read("off", "three.test"),                            # outside the granted hosts
        read("fresh", "four.test"),
        STOP,
    ]}
    calls = []
    lock = threading.Lock()

    def solve(spec, model, **kwargs):
        with lock:
            calls.append(spec.id)
        return receipt(spec, {"v": 1})

    result = triage("read", complete=planner([first, second]), solve_step=solve, max_parallel=4, max_turns=3,
                    granted_hosts=["one.test", "two.test", "four.test"])
    assert sorted(calls) == ["fresh", "seed"]
    assert trace(result, "dup")["reused"] is True
    assert trace(result, "auth")["status"] == "blocked_policy"
    assert "auth_state" in trace(result, "auth")["error"]
    assert trace(result, "off")["status"] == "blocked_policy"
    assert "outside" in trace(result, "off")["error"]


# ---------------------------------------------------------------- N2


def test_site_is_canonicalized_to_a_bare_authority():
    assert canonical_site("ONE.Test") == "one.test"
    assert canonical_site("https://One.Test:443/path#frag") == "one.test"
    assert canonical_site("localhost:8000") == "localhost:8000"
    for bad in ("one.test#admin", "user@one.test", "https://user:pw@one.test/", "one.test:99999",
                "one.test:80@evil.test", "one.test/path", "ftp://one.test/", "one.test:abc"):
        try:
            canonical_site(bad)
        except ValueError:
            continue
        raise AssertionError(f"{bad!r} was accepted")


def test_state_qualified_or_credentialed_site_never_reaches_the_leaf():
    calls = []
    for site in ("one.test#signedin", "user@one.test", "one.test:0"):
        plan = {"actions": [{"type": "run_step", "id": "read", "task": "read", "site": site,
                             "start_url": "http://one.test/"}]}
        result = triage("read", complete=planner([plan]), solve_step=lambda s, m, **k: calls.append(s),
                        max_turns=1, granted_auth_states=["signedin"])
        assert result.traces[0]["status"] == "failed", site
    assert calls == []


def test_atlas_site_key_is_authority_plus_granted_auth_state_only():
    plan = {"actions": [
        {"type": "run_step", "id": "read", "task": "read private data", "site": "One.Test",
         "start_url": "http://one.test/", "auth_state": "signedin"},
        {"type": "finish", "id": "done", "result": {"x": "@read.output"}},
    ]}
    specs = []

    def solve(spec, model, **kwargs):
        specs.append(spec)
        return receipt(spec, "x")

    result = triage("read", complete=planner([plan]), solve_step=solve, granted_auth_states=["signedin"])
    assert result.status == "completed"
    assert specs[0].site == "one.test"
    assert runtime.site_of(specs[0].to_task_dict()) == "one.test#signedin"

    bad_state = {"actions": [{"type": "run_step", "id": "read", "task": "read", "site": "one.test",
                              "start_url": "http://one.test/", "auth_state": "a#b"}]}
    calls = []
    result = triage("read", complete=planner([bad_state]), solve_step=lambda s, m, **k: calls.append(s),
                    max_turns=1, granted_auth_states=["a#b"])
    assert calls == [] and result.traces[0]["status"] == "failed"


# ---------------------------------------------------------------- N3


def test_deadline_closes_sessions_then_joins_slow_leaf_and_records_late_receipt():
    finished = threading.Event()
    closed = []

    def slow_solve(spec, model, **kwargs):
        time.sleep(0.3)
        finished.set()
        return receipt(spec, {"done": True}, actions=["click"], side_effects=[{"kind": "cart_add"}])

    plan = {"actions": [{"type": "run_step", "id": "mut", "task": "set the quantity to 2", "site": "shop.test",
                         "start_url": "http://shop.test/cart", "task_kind": "mutate",
                         "effect_class": "session_write", "session": "cart"}]}
    engine = CompassEngine(complete=planner([plan]), solve_step=slow_solve,
                           session_factory=lambda: "sid-1", close_session=lambda sid: closed.append(sid))
    result = engine.run(GoalSpec("change a cart value", max_time_s=0.05, granted_hosts=["shop.test"]))
    assert finished.is_set(), "run() returned while the leaf worker was still running"
    assert closed == ["sid-1"]
    assert result.status == "timeout"
    assert result.result is None
    assert result.receipts == []
    assert len(result.late_receipts) == 1
    late = result.late_receipts[0]
    assert late["late"] is True
    assert late["script_actions"] == ["click"]
    assert late["side_effects"] == [{"kind": "cart_add"}]
    assert "late_receipts" in result.to_dict()
    out = result.to_run_output()
    assert out["late_receipts"] == result.late_receipts
    assert out["nav_log"] == [], "late work is never navigation provenance"
    assert not [t for t in threading.enumerate() if t.name.startswith("atlas-compass") and t.is_alive()]


def test_parallel_deadline_joins_every_worker():
    done = []
    lock = threading.Lock()

    def slow_solve(spec, model, **kwargs):
        time.sleep(0.2)
        with lock:
            done.append(spec.id)
        return receipt(spec, {"v": 1})

    plan = {"actions": [read("a", "one.test"), read("b", "two.test")]}
    result = triage("read", complete=planner([plan]), solve_step=slow_solve, max_parallel=2, max_time_s=0.05)
    assert sorted(done) == ["a", "b"]
    assert result.status == "timeout"
    assert sorted(r["task_id"] for r in result.late_receipts) == ["a", "b"]


def test_hard_grace_cap_is_reported_when_a_worker_outlives_it():
    def slow_solve(spec, model, **kwargs):
        time.sleep(0.25)
        return receipt(spec, {"v": 1})

    plan = {"actions": [read("a", "one.test")]}
    engine = CompassEngine(complete=planner([plan]), solve_step=slow_solve, late_join_grace_s=0.01)
    result = engine.run(GoalSpec("read", max_time_s=0.05))
    assert result.status == "timeout"
    assert result.metadata.get("unjoined_workers") == 1
    time.sleep(0.3)


def test_planner_is_not_retried_after_the_deadline():
    calls = []

    def slow_bad_complete(model, system, prompt, json_schema=None, timeout_s=180):
        calls.append(timeout_s)
        time.sleep(0.06)
        return {"json": None, "text": "not json"}

    result = triage("read", complete=slow_bad_complete, solve_step=lambda s, m, **k: None, max_time_s=0.03,
                    max_turns=5)
    assert result.status == "timeout"
    assert len(calls) == 1
    assert calls[0] <= 0.03


# ---------------------------------------------------------------- N4


def _compute_run(expression, result_value, output=None):
    plan = {"actions": [
        {"type": "run_step", "id": "read", "task": "read the price", "site": "one.test",
         "start_url": "http://one.test/"},
        {"type": "compute", "id": "calc", "expression": expression, "inputs": {"p": "@read.output.price"}},
        {"type": "finish", "id": "done", "result": result_value, "sources": ["calc"]},
    ]}
    return triage("price", complete=planner([plan]),
                  solve_step=lambda s, m, **k: receipt(s, output or {"price": 5}), plan_reuse=False)


def test_mixed_compute_record_grounds_only_the_receipt_derived_field():
    expr = '{"price": p * 2, "currency": "GBP"}'
    assert _compute_run(expr, {"price": "@calc.price"}).status == "completed"
    assert _compute_run(expr, {"price": "@calc.output.price"}).status == "completed"
    literal = _compute_run(expr, {"currency": "@calc.currency"})
    assert literal.status == "abstained" and "ungrounded" in literal.reason
    assert _compute_run(expr, {"record": "@calc"}).status == "abstained"
    assert _compute_run('[p, 99]', {"x": "@calc.1"}).status == "abstained"
    assert _compute_run('[p, 99]', {"x": "@calc.0"}).status == "completed"


def test_conditional_compute_uses_only_the_evaluated_branch():
    assert _compute_run("p if p > 0 else 99", {"x": "@calc"}).status == "completed"
    assert _compute_run("p if p < 0 else 99", {"x": "@calc"}).status == "abstained"
    assert _compute_run("p or 99", {"x": "@calc"}).status == "completed"
    assert _compute_run("p or 99", {"x": "@calc"}, output={"price": 0}).status == "abstained"


# ---------------------------------------------------------------- N5


def test_read_cache_key_distinguishes_fragment_task_case_and_answer_format():
    pairs = [
        (read("a", "one.test", start_url="http://one.test/#/a"), read("b", "one.test", start_url="http://one.test/#/b")),
        (read("a", "one.test", task="Read the Value"), read("b", "one.test", task="read the value")),
        (read("a", "one.test", answer_format="number"), read("b", "one.test", answer_format="text")),
        (read("a", "one.test", start_url="http://one.test/?q=1"), read("b", "one.test", start_url="http://one.test/?q=2")),
        # Inner whitespace is task text (code, quoted values); only the ends are stripped.
        (read("a", "one.test", task="read   the value"), read("b", "one.test", task="read the value")),
    ]
    for first, second in pairs:
        calls = []

        def solve(spec, model, **kwargs):
            calls.append(spec.id)
            return receipt(spec, {"v": spec.id})

        result = triage("read", complete=planner([{"actions": [first]}, {"actions": [second, STOP]}]),
                        solve_step=solve, max_turns=3)
        assert calls == ["a", "b"], (first, second)
        assert trace(result, "b")["reused"] is False

    calls = []
    same = [read("a", "one.test", task="  read the value 	"), read("b", "one.test", task="read the value")]
    triage("read", complete=planner([{"actions": [same[0]]}, {"actions": [same[1], STOP]}]),
           solve_step=lambda s, m, **k: calls.append(s.id) or receipt(s, {"v": 1}), max_turns=3)
    assert calls == ["a"], "leading/trailing whitespace differences are the same request"


# ---------------------------------------------------------------- N7


def test_request_only_token_is_not_page_evidence():
    class Spec:
        id = "x"
        site = "one.test"
        task_kind = "extract_value"
        effect_class = "read_only"
        start_url = "http://one.test/"
        session_id = None

    r = receipt(Spec(), "Price 5", evidence={
        "requests": [{"method": "GET", "url": "https://one.test/api?token=SECRETTOKEN"}],
        "redirect_chain": ["https://one.test/r?token=SECRETREDIRECT"],
        "network_urls": ["https://cdn.test/x?k=SECRETNET"],
        "evidence": [{"quote": "Price 5"}],
        "visited_urls": ["http://one.test/"],
    })
    d = receipt_public_dict(r)
    assert d["verifier_quote"] == "Price 5"
    for token in ("SECRETTOKEN", "SECRETREDIRECT", "SECRETNET"):
        assert token not in (d["verifier_quote"] or "")
        assert token not in json.dumps(d["evidence"])
        assert token not in json.dumps(d["raw_contract"]["evidence"])
        assert token not in json.dumps(d["visited_urls"])
    assert any("SECRETTOKEN" in json.dumps(x) for x in d["requests"])
    assert any("SECRETREDIRECT" in u for u in d["redirect_chain"])
    assert any("SECRETNET" in u for u in d["network_urls"])


# ---------------------------------------------------------------- N15


def test_automatic_reread_keeps_the_granted_auth_state():
    plan = {"actions": [{"type": "run_step", "id": "mut", "task": "set a preference", "site": "one.test",
                         "start_url": "http://one.test/settings", "task_kind": "mutate",
                         "effect_class": "session_write", "auth_state": "member"}]}
    specs = []

    def solve(spec, model, **kwargs):
        specs.append(spec)
        if spec.id == "mut":
            return receipt(spec, status="failed", verified=False, errors=["write failed"])
        return receipt(spec, {"state": "unchanged"})

    result = triage("change a setting", complete=planner([plan]), solve_step=solve, max_turns=1,
                    granted_hosts=["one.test"], granted_auth_states=["member"])
    assert [s.id for s in specs][0] == "mut"
    reread = specs[1]
    assert "reread" in reread.id
    assert reread.auth_state == "member"
    assert reread.session_id == specs[0].session_id
    assert trace(result, reread.id)["action"]["auth_state"] == "member"


# ---------------------------------------------------------------- R11


def test_goal_hosts_are_extracted_from_urls_and_bare_domains():
    assert goal_hosts("Compare example.org with https://Shop.Test:8443/cart?x=1.") == {"example.org", "shop.test:8443"}
    assert goal_hosts("find the cheapest item, version 3.11") == frozenset()


def test_goal_without_hosts_allows_reads_anywhere_but_writes_need_a_grant():
    plan = {"actions": [read("r", "any.test"),
                        {"type": "run_step", "id": "w", "task": "set a preference", "site": "any.test",
                         "start_url": "http://any.test/", "task_kind": "mutate", "effect_class": "session_write"},
                        STOP]}
    calls = []
    result = triage("change a setting", complete=planner([plan]),
                    solve_step=lambda s, m, **k: calls.append(s.id) or receipt(s, {"v": 1}))
    assert calls == ["r"]
    assert trace(result, "w")["status"] == "blocked_policy"
    assert "explicit host grant" in trace(result, "w")["error"]


def test_goal_named_host_allows_writes_there_only_and_linked_hosts_are_read_only():
    first = {"actions": [read("r1", "shop.test")]}
    second = {"actions": [
        read("linked", "docs.test"),
        read("unlinked", "other.test"),
        {"type": "run_step", "id": "w-linked", "task": "set a preference", "site": "docs.test",
         "start_url": "http://docs.test/", "task_kind": "mutate", "effect_class": "session_write"},
        {"type": "run_step", "id": "w-named", "task": "set the quantity to 2", "site": "shop.test",
         "start_url": "http://shop.test/cart", "task_kind": "mutate", "effect_class": "session_write"},
        STOP,
    ]}
    calls = []

    def solve(spec, model, **kwargs):
        calls.append(spec.id)
        if spec.id == "r1":
            return receipt(spec, {"v": 1}, evidence={"visited_urls": ["http://shop.test/", "http://docs.test/page"]})
        return receipt(spec, {"v": 2}, actions=["fill"] if spec.task_kind == "mutate" else None)

    result = triage("update the cart at https://shop.test/cart", complete=planner([first, second]),
                    solve_step=solve, max_turns=3)
    assert "linked" in calls and "w-named" in calls
    assert "unlinked" not in calls and "w-linked" not in calls
    assert trace(result, "unlinked")["status"] == "blocked_policy"
    assert trace(result, "w-linked")["status"] == "blocked_policy"


def test_failed_planner_call_still_counts_sent_attempts_and_spend():
    from atlas.compass.engine import CompassEngine

    class Sent(RuntimeError):
        attempts = 2
        usd_settled = 0.01
        usd_reserved = 0.05

    def complete(*_a, **_k):
        raise Sent("timed out after sending")

    eng = CompassEngine(compass_model="opus", leaf_model="gpt-6.1-sol", complete=complete,
                        solve_step=lambda *a, **k: None)
    res = eng.run("Report the title of the page at https://example.test/")
    assert res.planner_calls == 2
    assert abs(res.planner_usd - 0.01) < 1e-9
    assert abs(res.planner_usd_held - 0.05) < 1e-9
