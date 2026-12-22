"""Offline regressions for the round-4 engine review findings (sequence provenance, incomplete audits,
parallel progress credit, scheme-aware port scope)."""
import threading
import time

import pytest

from atlas.contract import ExecutionReceipt
from atlas.compass import triage
from atlas.compass.engine import canonical_site
from atlas.compass.safety import GrantedScope, check_scope, normalize_host, validate_start_url


def receipt(spec, output=None, *, status="ok", verified=True, evidence=None):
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
        evidence=dict(evidence or {}),
        errors=[] if status == "ok" else ["leaf abstained"],
    )


def planner(responses):
    state = {"i": 0}

    def complete(model, system, prompt, json_schema=None, timeout_s=180):
        idx = min(state["i"], len(responses) - 1)
        state["i"] += 1
        return {"json": responses[idx], "text": "", "usd": 0.0, "latency_s": 0.0}

    return complete


STOP = {"type": "abstain", "id": "stop", "result": {"found": False}, "reason": "done testing"}


def read(action_id, host):
    return {"type": "run_step", "id": action_id, "task": f"read the value on {host}", "site": host,
            "start_url": f"http://{host}/"}


# ---------------------------------------------------------------- 2. per-element sequence provenance


def _compute_run(expression):
    plan = {"actions": [
        read("read", "one.test"),
        {"type": "compute", "id": "calc", "expression": expression, "inputs": {"records": "@read.output.records"}},
        {"type": "finish", "id": "done", "result": {"x": "@calc"}, "sources": ["calc"]},
    ]}
    out = {"records": [{"n": 1}, {"n": 2}]}
    return triage("records", complete=planner([plan, {"actions": [STOP]}]), max_turns=2,
                  solve_step=lambda s, m, **k: receipt(s, out))


@pytest.mark.parametrize("expression, expected, value", [
    # The filter is empty, so the selection lands on the appended planner literal.
    ('first(where(records, "n", ">", 100) + [{"n": 999}]).n', "abstained", None),
    ('first(where(records, "n", ">", 0) + [{"n": 999}]).n', "completed", 1),
    ('first(records + [{"n": 999}]).n', "completed", 1),
    ('sorted(pluck(records, "n") + [0])[0]', "abstained", None),
    ('sorted(pluck(records, "n") + [999])[0]', "completed", 1),
    ('sorted(pluck(records, "n") + [999])[2]', "abstained", None),
    ('max(pluck(records, "n") + [999])', "abstained", None),
    ('len(records + [{"n": 999}])', "abstained", None),        # aggregate over mixed elements
    ('first(where(records + [{"n": 999}], "n", ">", 100)).n', "abstained", None),  # filter of mixed input
    ('first(pluck(records, "n") * 2)', "abstained", None),     # repetition is not attributable
])
def test_sequence_ops_keep_per_element_provenance(expression, expected, value):
    result = _compute_run(expression)
    assert result.status == expected, (expression, result.reason)
    if expected == "completed":
        assert result.result == {"x": value}
    else:
        assert "ungrounded" in (result.reason or "")


# ---------------------------------------------------------------- 3. run-level audit_incomplete


def _audit_run(solve, *, plan=None, **kwargs):
    plan = plan or {"actions": [read("r", "one.test"),
                                {"type": "finish", "id": "done", "result": {"x": "@r.output"}, "sources": ["r"]}]}
    return triage("read one.test", complete=planner([plan, {"actions": [STOP]}]), max_turns=2,
                  solve_step=solve, **kwargs)


def test_clean_run_reports_a_complete_audit():
    result = _audit_run(lambda s, m, **k: receipt(s, "x"))
    assert result.status == "completed"
    assert result.metadata["audit_incomplete"] is False
    assert result.to_run_output()["audit_incomplete"] is False


@pytest.mark.parametrize("evidence", [{"requests_truncated": True}, {"requests_lost": True},
                                      {"request_audit_error": "log unavailable"}])
def test_truncated_or_errored_audit_marks_the_run_incomplete(evidence):
    result = _audit_run(lambda s, m, **k: receipt(s, "x", evidence=evidence))
    assert result.metadata["audit_incomplete"] is True
    assert result.to_run_output()["audit_incomplete"] is True


def test_failed_attempt_with_truncated_audit_marks_the_run_incomplete():
    plan = {"actions": [read("bad", "one.test"), read("good", "two.test"),
                        {"type": "finish", "id": "done", "result": {"x": "@good.output"}, "sources": ["good"]}]}

    def solve(spec, model, **kwargs):
        if spec.id == "bad":
            return receipt(spec, None, status="failed", verified=False, evidence={"requests_truncated": True})
        return receipt(spec, "x")

    result = triage("read one.test and two.test", complete=planner([plan, {"actions": [STOP]}]), max_turns=2,
                    solve_step=solve)
    assert result.status == "completed"
    assert result.metadata["audit_incomplete"] is True
    assert result.to_run_output()["audit_incomplete"] is True


def test_leaf_exception_marks_the_run_incomplete():
    def solve(spec, model, **kwargs):
        raise RuntimeError("worker crashed")

    result = _audit_run(solve)
    assert result.status != "completed"
    assert result.metadata["audit_incomplete"] is True


def test_late_receipt_with_truncated_audit_marks_the_run_incomplete():
    def solve(spec, model, **kwargs):
        time.sleep(0.6)
        return receipt(spec, "x", evidence={"requests_truncated": True})

    result = _audit_run(solve, max_time_s=0.2, hard_max_time_s=5.0, progress_credit_s=0.0)
    assert result.status == "timeout"
    assert result.late_receipts, "the late worker was joined and recorded"
    assert result.metadata["audit_incomplete"] is True
    assert result.to_run_output()["audit_incomplete"] is True


# ---------------------------------------------------------------- 8. parallel progress credit


def _parallel_plan():
    return {"actions": [
        read("ra", "a.test"), read("rb", "b.test"),
        {"type": "finish", "id": "done", "result": {"a": "@ra.output", "b": "@rb.output"}, "sources": ["ra", "rb"]},
    ]}


def test_parallel_sibling_finishing_inside_earned_credit_counts():
    a_done = threading.Event()

    def solve(spec, model, **kwargs):
        if spec.site == "a.test":
            time.sleep(0.1)
            a_done.set()
            return receipt(spec, "A")
        a_done.wait(5)
        time.sleep(0.8)  # finishes after the 0.5 s base deadline but inside A's 2 s credit
        return receipt(spec, "B")

    result = triage("read a.test and b.test", complete=planner([_parallel_plan(), {"actions": [STOP]}]),
                    max_turns=2, solve_step=solve, max_time_s=0.5, hard_max_time_s=10.0, progress_credit_s=2.0)
    assert result.status == "completed", result.reason
    assert result.result == {"a": "A", "b": "B"}
    assert not result.late_receipts
    assert result.metadata["time_budget"]["progress_credit_s"] == pytest.approx(2.0)


def test_parallel_sibling_finishing_after_the_extended_deadline_is_late():
    a_done = threading.Event()

    def solve(spec, model, **kwargs):
        if spec.site == "a.test":
            time.sleep(0.1)
            a_done.set()
            return receipt(spec, "A")
        a_done.wait(5)
        time.sleep(3.0)  # past the base 2 s plus A's 0.3 s credit, with time for a busy machine to start the threads
        return receipt(spec, "B")

    result = triage("read a.test and b.test", complete=planner([_parallel_plan(), {"actions": [STOP]}]),
                    max_turns=2, solve_step=solve, max_time_s=2.0, hard_max_time_s=10.0, progress_credit_s=0.3)
    assert result.status == "timeout"
    assert [r["task_id"] for r in result.receipts] == ["ra"]
    assert [r["task_id"] for r in result.late_receipts] == ["rb"]


def test_leaf_with_a_deadline_parameter_receives_the_current_absolute_deadline():
    seen = []

    def solve(spec, model, deadline=None):
        seen.append(deadline)
        return receipt(spec, "x")

    before = time.monotonic()
    result = _audit_run(solve, max_time_s=60.0)
    assert result.status == "completed"
    assert len(seen) == 1 and callable(seen[0]) and not isinstance(seen[0], float)
    assert before + 59.0 < seen[0]() <= time.monotonic() + 60.0


# ---------------------------------------------------------------- 10. scheme-aware port scope


@pytest.mark.parametrize("value, expected", [
    ("https://host.test:80", "host.test:80"),
    ("https://host.test:80/path", "host.test:80"),
    ("http://host.test:80/", "host.test"),
    ("https://host.test:443/", "host.test"),
    ("http://host.test:443/", "host.test:443"),
    ("host.test:443", "host.test:443"),
    ("host.test:80", "host.test:80"),
    ("host.test", "host.test"),
])
def test_one_scheme_aware_authority_parser(value, expected):
    assert canonical_site(value) == expected
    assert normalize_host(value) == expected


def test_port_specific_grant_never_grants_the_bare_host():
    scope = GrantedScope(hosts=frozenset({canonical_site("https://host.test:80")}))
    assert check_scope({"site": "host.test"}, scope) is not None
    assert check_scope({"start_url": "https://host.test/"}, scope) is not None
    assert check_scope({"start_url": "https://host.test:80/a", "site": "host.test:80"}, scope) is None
    assert validate_start_url("https://host.test:443/", "host.test") is None
    assert validate_start_url("https://host.test:80/", "host.test") is not None


def test_engine_refuses_bare_host_step_against_port_specific_grant():
    plan = {"actions": [
        {"type": "run_step", "id": "r", "task": "read the value", "site": "host.test",
         "start_url": "https://host.test/"},
        STOP,
    ]}
    calls = []

    def solve(spec, model, **kwargs):
        calls.append(spec.site)
        return receipt(spec, "x")

    result = triage("read the value", complete=planner([plan]), max_turns=1, solve_step=solve,
                    granted_hosts=["https://host.test:80"])
    assert calls == []
    assert "scope" in (result.traces[0]["error"] or "")

    ok_plan = {"actions": [
        {"type": "run_step", "id": "r", "task": "read the value", "site": "host.test:80",
         "start_url": "https://host.test:80/"},
        {"type": "finish", "id": "done", "result": {"x": "@r.output"}, "sources": ["r"]},
    ]}
    result = triage("read the value", complete=planner([ok_plan]), max_turns=1, solve_step=solve,
                    granted_hosts=["https://host.test:80"])
    assert result.status == "completed", result.reason
    assert calls == ["host.test:80"]
