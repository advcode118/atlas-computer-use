import json
import threading
import time

import httpx
import pytest

from atlas import llm


class Resp:
    status_code = 200
    text = ""

    def __init__(self, usage):
        self.usage = usage

    def json(self):
        return {"status": "completed", "usage": self.usage,
                "output": [{"type": "message", "content": [{"type": "output_text", "text": '{"ok": true}'}]}]}


def setup_ledger(monkeypatch, tmp_path, cap=100.0):
    monkeypatch.setattr(llm, "LEDGER", tmp_path / "ledger.json")
    monkeypatch.setattr(llm, "CAP_USD", cap)
    monkeypatch.setattr(llm, "_key", lambda: "key")
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)


def test_concurrent_threads_cannot_exceed_cap(monkeypatch, tmp_path):
    user = "json"
    worst = (llm._input_token_upper_bound("", user) * llm.PRICES["gpt-6-luna"]["in"]
             + llm.PRICES["gpt-6-luna"]["out"]) / 1e6
    setup_ledger(monkeypatch, tmp_path, cap=worst * 2.05)
    usage = {"input_tokens": llm._input_token_upper_bound("", user), "output_tokens": 1,
             "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}}

    def post(*a, **k):
        time.sleep(0.02)
        return Resp(usage)

    monkeypatch.setattr(llm.httpx, "post", post)
    results = []

    def worker():
        try:
            results.append(("ok", llm.call("gpt-6-luna", "", user, max_out=1, retries=0)))
        except llm.BudgetExceeded as e:
            results.append(("budget", e))

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert [kind for kind, _ in results].count("ok") == 2
    assert [kind for kind, _ in results].count("budget") == 4
    led = json.loads((tmp_path / "ledger.json").read_text())
    assert led["reservations"] == {}
    assert round(sum(c["usd"] for c in led["calls"]), 8) <= worst * 2.05


def test_network_failure_releases_reservation(monkeypatch, tmp_path):
    setup_ledger(monkeypatch, tmp_path)

    def post(*a, **k):
        raise httpx.ConnectError("no connection")

    monkeypatch.setattr(llm.httpx, "post", post)
    with pytest.raises(RuntimeError, match="failed after retries"):
        llm.call("gpt-6-luna", "", "json", max_out=1, retries=0)
    led = json.loads((tmp_path / "ledger.json").read_text())
    assert led["reservations"] == {} and led["calls"] == []
    assert llm.spent() == 0.0 and llm.reserved() == 0.0


def test_json_schema_is_included_in_worst_case_reservation(monkeypatch, tmp_path):
    setup_ledger(monkeypatch, tmp_path)
    seen = []

    def post(*a, **k):
        led = json.loads((tmp_path / "ledger.json").read_text())
        seen.append(next(iter(led["reservations"].values()))["usd"])
        return Resp({"input_tokens": 0, "output_tokens": 0})

    monkeypatch.setattr(llm.httpx, "post", post)
    llm.call("gpt-6-luna", "", "json", max_out=1, retries=0)
    schema = {"type": "object", "properties": {"x": {"type": "string", "description": "long" * 100}}}
    llm.call("gpt-6-luna", "", "json", max_out=1, retries=0, json_schema=schema)
    assert seen[1] > seen[0]


def test_aged_reservation_is_never_released_and_still_counts(monkeypatch, tmp_path):
    # A reservation left by a crashed process stays on disk and counts against the cap, however old it is.
    setup_ledger(monkeypatch, tmp_path, cap=1.5)
    (tmp_path / "ledger.json").write_text(json.dumps({
        "cap_usd": 1.5, "prices": llm.PRICES, "calls": [],
        "reservations": {"old": {"created_epoch": time.time() - 30 * 86400, "ts": "2026-01-01T00:00:00",
                                 "usd": 1.0, "status": "reserved"}},
    }))
    assert not hasattr(llm, "STALE_RESERVATION_S")
    assert llm.reserved() == 1.0
    assert "old" in json.loads((tmp_path / "ledger.json").read_text())["reservations"]
    with pytest.raises(llm.BudgetExceeded):
        llm._reserve("gpt-6-luna", 0.6, "t", "medium")


def _ledger(tmp_path):
    return json.loads((tmp_path / "ledger.json").read_text())


@pytest.mark.parametrize("exc", [
    httpx.ReadTimeout("read timed out"),
    httpx.RemoteProtocolError("server disconnected"),
    httpx.ReadError("connection reset by peer"),
    httpx.WriteTimeout("write timed out"),
])
def test_ambiguous_transport_failure_keeps_reservation_unreconciled(monkeypatch, tmp_path, exc):
    setup_ledger(monkeypatch, tmp_path)

    def post(*a, **k):
        raise exc

    monkeypatch.setattr(llm.httpx, "post", post)
    with pytest.raises(RuntimeError, match="failed after retries"):
        llm.call("gpt-6-luna", "", "json", max_out=10, retries=1)
    held = list(_ledger(tmp_path)["reservations"].values())
    assert len(held) == 2 and all(r["status"] == "unreconciled" for r in held)
    assert llm.reserved() == round(sum(r["usd"] for r in held), 6) > 0
    assert llm.summary()["unreconciled"] == 2


def test_server_error_and_malformed_success_stay_reserved(monkeypatch, tmp_path):
    setup_ledger(monkeypatch, tmp_path)

    class ServerError:
        status_code = 502
        text = "bad gateway"

    class Malformed(Resp):
        def json(self):
            raise ValueError("not json")

    responses = [ServerError(), Malformed({})]
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: responses.pop(0))
    with pytest.raises(RuntimeError, match="failed after retries"):
        llm.call("gpt-6-luna", "", "json", max_out=10, retries=1)
    held = list(_ledger(tmp_path)["reservations"].values())
    assert sorted(r["reason"].split(":")[0] for r in held) == ["HTTP 502", "malformed success"]
    assert _ledger(tmp_path)["calls"] == []


@pytest.mark.parametrize("status, text", [(401, "invalid api key"), (400, "bad request"), (422, "invalid schema"),
                                          (429, "rate limit reached for requests")])
def test_known_unbilled_http_errors_release_immediately(monkeypatch, tmp_path, status, text):
    setup_ledger(monkeypatch, tmp_path)

    class Err:
        status_code = status

    Err.text = text
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: Err())
    with pytest.raises(RuntimeError):
        llm.call("gpt-6-luna", "", "json", max_out=10, retries=0)
    assert _ledger(tmp_path)["reservations"] == {} and llm.reserved() == 0.0


def test_crash_between_reserve_and_settle_leaves_reservation_counting(monkeypatch, tmp_path):
    setup_ledger(monkeypatch, tmp_path)

    def post(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(llm.httpx, "post", post)
    with pytest.raises(KeyboardInterrupt):
        llm.call("gpt-6-luna", "", "json", max_out=10, retries=0)
    held = list(_ledger(tmp_path)["reservations"].values())
    assert len(held) == 1 and llm.reserved() == round(held[0]["usd"], 6) > 0


def test_manual_reconcile_replaces_hold_with_actual_charge(monkeypatch, tmp_path):
    setup_ledger(monkeypatch, tmp_path)
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: (_ for _ in ()).throw(httpx.ReadTimeout("t")))
    with pytest.raises(RuntimeError):
        llm.call("gpt-6-luna", "", "json", max_out=10, retries=0)
    rid = next(iter(_ledger(tmp_path)["reservations"]))
    llm.reconcile_reservation(rid, 0.0003)
    assert llm.reserved() == 0.0 and llm.spent() == 0.0003
    assert _ledger(tmp_path)["calls"][0]["reconciled_from"] == rid


def test_timeout_is_passed_to_httpx(monkeypatch, tmp_path):
    setup_ledger(monkeypatch, tmp_path)
    seen = []

    def post(*a, **k):
        seen.append(k["timeout"])
        return Resp({"input_tokens": 1, "output_tokens": 1})

    monkeypatch.setattr(llm.httpx, "post", post)
    llm.call("gpt-6-luna", "", "json", max_out=1, retries=0, timeout=7.5)
    assert seen == [7.5]


def test_success_settles_reservation_to_actual_cost(monkeypatch, tmp_path):
    setup_ledger(monkeypatch, tmp_path)

    def post(*a, **k):
        return Resp({"input_tokens": 1, "output_tokens": 1})

    monkeypatch.setattr(llm.httpx, "post", post)
    out = llm.call("gpt-6-luna", "", "json", max_out=6000, retries=0)
    actual = llm.cost("gpt-6-luna", out["usage"])
    led = json.loads((tmp_path / "ledger.json").read_text())
    assert led["reservations"] == {}
    assert led["calls"][0]["usd"] == round(actual, 6)
    assert llm.spent() == round(actual, 6)
    worst = (llm._input_token_upper_bound("", "json") * llm.PRICES["gpt-6-luna"]["in"]
             + 6000 * llm.PRICES["gpt-6-luna"]["out"]) / 1e6
    assert actual < worst


def _worst(max_out, user="json"):
    return (llm._input_token_upper_bound("", user) * llm.PRICES["gpt-6-luna"]["in"]
            + max_out * llm.PRICES["gpt-6-luna"]["out"]) / 1e6


@pytest.mark.parametrize("usage", [
    None, {}, {"input_tokens": 5}, {"input_tokens": -1, "output_tokens": 1},
    {"input_tokens": float("nan"), "output_tokens": 1}, {"input_tokens": 1, "output_tokens": float("inf")},
    {"input_tokens": True, "output_tokens": 1}, {"input_tokens": "10", "output_tokens": 1},
    {"input_tokens": 1.5, "output_tokens": 1},
    {"input_tokens": 1, "output_tokens": 1, "input_tokens_details": {"cached_tokens": -3}},
    {"input_tokens": 1, "output_tokens": 1, "input_tokens_details": {"cached_tokens": 5}},
])
def test_success_without_valid_usage_keeps_worst_case_held(monkeypatch, tmp_path, usage):
    setup_ledger(monkeypatch, tmp_path)
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: Resp(usage))
    out = llm.call("gpt-6-luna", "", "json", max_out=100, retries=0)
    worst = _worst(100)
    assert out["text"] == '{"ok": true}' and out["usage_unverified"] is True
    assert out["usd"] == pytest.approx(worst) and out["usd_reserved"] == round(worst, 6)
    led = _ledger(tmp_path)
    assert led["calls"] == []  # never settled at $0
    held = list(led["reservations"].values())
    assert len(held) == 1 and held[0]["status"] == "unreconciled"
    assert held[0]["reason"].startswith("success without valid usage")
    assert llm.reserved() == round(worst, 6) and llm.spent() == 0.0


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -0.01, "abc", None, True])
def test_reconcile_rejects_non_finite_or_negative_amounts(monkeypatch, tmp_path, bad):
    setup_ledger(monkeypatch, tmp_path)
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: Resp(None))
    llm.call("gpt-6-luna", "", "json", max_out=10, retries=0)
    rid = next(iter(_ledger(tmp_path)["reservations"]))
    with pytest.raises(ValueError):
        llm.reconcile_reservation(rid, bad)
    assert rid in _ledger(tmp_path)["reservations"]  # the hold is untouched


class _Clock:
    """A fake monotonic clock that time.sleep advances, so deadline tests run instantly."""

    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def _clocked(monkeypatch, tmp_path):
    setup_ledger(monkeypatch, tmp_path)
    clock = _Clock()
    monkeypatch.setattr(llm.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(llm.time, "sleep", clock.sleep)
    return clock


def test_deadline_caps_each_attempt_http_timeout(monkeypatch, tmp_path):
    clock = _clocked(monkeypatch, tmp_path)
    seen = []

    def post(*a, **k):
        seen.append(k["timeout"])
        return Resp({"input_tokens": 1, "output_tokens": 1})

    monkeypatch.setattr(llm.httpx, "post", post)
    out = llm.call("gpt-6-luna", "", "json", max_out=1, retries=0, timeout=240, deadline=clock.now + 12)
    assert seen == [12] and out["attempts"] == 1 and out["usd_reserved"] == 0.0


def test_timeout_after_send_never_retries_past_deadline_and_reports_the_attempt(monkeypatch, tmp_path):
    clock = _clocked(monkeypatch, tmp_path)
    posts = []

    def post(*a, **k):
        posts.append(k["timeout"])
        clock.now += k["timeout"]  # the read timed out after using the whole allowance
        raise httpx.ReadTimeout("read timed out")

    monkeypatch.setattr(llm.httpx, "post", post)
    with pytest.raises(llm.CallTimedOut) as info:
        llm.call("gpt-6-luna", "", "json", max_out=10, retries=2, timeout=240, deadline=clock.now + 20)
    assert posts == [20]  # one attempt, capped at the time left; no retry or backoff past the deadline
    assert info.value.attempts == 1 and info.value.usd_settled == 0.0
    assert info.value.usd_reserved == round(_worst(10), 6) == llm.reserved()


def test_backoff_that_would_cross_the_deadline_is_not_started(monkeypatch, tmp_path):
    clock = _clocked(monkeypatch, tmp_path)
    posts = []

    class ServerError:
        status_code = 503
        text = "unavailable"

    def post(*a, **k):
        posts.append(1)
        return ServerError()

    monkeypatch.setattr(llm.httpx, "post", post)
    start = clock.now
    with pytest.raises(llm.CallFailed) as info:
        llm.call("gpt-6-luna", "", "json", max_out=10, retries=2, deadline=start + 4)  # 5s backoff > 4s left
    assert len(posts) == 1 and clock.now == start  # no sleep was started
    assert info.value.attempts == 1 and info.value.usd_reserved == round(_worst(10), 6)


def test_expired_deadline_sends_nothing(monkeypatch, tmp_path):
    clock = _clocked(monkeypatch, tmp_path)
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: pytest.fail("must not send"))
    with pytest.raises(llm.CallTimedOut) as info:
        llm.call("gpt-6-luna", "", "json", max_out=10, deadline=clock.now)
    assert info.value.attempts == 0 and info.value.usd_reserved == 0.0
    assert llm.reserved() == 0.0  # nothing was even reserved


def test_success_after_ambiguous_attempt_reports_every_sent_attempt(monkeypatch, tmp_path):
    setup_ledger(monkeypatch, tmp_path)

    class ServerError:
        status_code = 502
        text = "bad gateway"

    responses = [ServerError(), Resp({"input_tokens": 1, "output_tokens": 1})]
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: responses.pop(0))
    out = llm.call("gpt-6-luna", "", "json", max_out=10, retries=1)
    assert out["attempts"] == 2 and out["usd_reserved"] == round(_worst(10), 6)
    assert out["usd"] == llm.cost("gpt-6-luna", {"input_tokens": 1, "output_tokens": 1})


def test_exhausted_retries_after_read_timeouts_raise_call_timed_out(monkeypatch, tmp_path):
    setup_ledger(monkeypatch, tmp_path)
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: (_ for _ in ()).throw(httpx.ReadTimeout("t")))
    with pytest.raises(llm.CallTimedOut, match="failed after retries") as info:
        llm.call("gpt-6-luna", "", "json", max_out=10, retries=1)
    assert info.value.attempts == 2 and info.value.usd_reserved == round(2 * _worst(10), 6)


def test_connect_errors_are_not_counted_as_sent(monkeypatch, tmp_path):
    setup_ledger(monkeypatch, tmp_path)
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("down")))
    with pytest.raises(llm.CallFailed) as info:
        llm.call("gpt-6-luna", "", "json", max_out=10, retries=1)
    assert not isinstance(info.value, llm.CallTimedOut)
    assert info.value.attempts == 0 and info.value.usd_reserved == 0.0


def test_deadline_spent_waiting_for_the_ledger_lock_releases_the_hold_and_sends_nothing(monkeypatch, tmp_path):
    clock = _clocked(monkeypatch, tmp_path)
    real_reserve = llm._reserve

    def slow_reserve(*a, **k):
        clock.now += 30  # the ledger lock was held by another process past the deadline
        return real_reserve(*a, **k)

    monkeypatch.setattr(llm, "_reserve", slow_reserve)
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: pytest.fail("must not send"))
    with pytest.raises(llm.CallTimedOut) as info:
        llm.call("gpt-6-luna", "", "json", max_out=10, retries=2, deadline=clock.now + 10)
    assert info.value.attempts == 0 and info.value.usd_reserved == 0.0
    assert llm.reserved() == 0.0 and not _ledger(tmp_path).get("reservations")


def test_lock_wait_shrinks_the_attempt_http_timeout(monkeypatch, tmp_path):
    clock = _clocked(monkeypatch, tmp_path)
    real_reserve = llm._reserve
    seen = []

    def slow_reserve(*a, **k):
        clock.now += 4
        return real_reserve(*a, **k)

    def post(*a, **k):
        seen.append(k["timeout"])
        return Resp({"input_tokens": 1, "output_tokens": 1})

    monkeypatch.setattr(llm, "_reserve", slow_reserve)
    monkeypatch.setattr(llm.httpx, "post", post)
    llm.call("gpt-6-luna", "", "json", max_out=1, retries=0, timeout=240, deadline=clock.now + 10)
    assert seen == [6]


def test_callable_deadline_is_reevaluated_for_retry_timeout_caps(monkeypatch, tmp_path):
    clock = _clocked(monkeypatch, tmp_path)
    posts = []

    class ServerError:
        status_code = 503
        text = "unavailable"

    def post(*a, **k):
        posts.append(k["timeout"])
        clock.now += 4
        return ServerError()

    monkeypatch.setattr(llm.httpx, "post", post)
    end = clock.now + 10
    with pytest.raises(llm.CallFailed):
        llm.call("gpt-6-luna", "", "json", max_out=10, retries=2, timeout=240, deadline=lambda: end)
    assert posts == [10, 1]


def _claude_stream(cost=0.01):
    return [
        {"type": "system", "subtype": "init", "apiKeySource": "none", "model": "claude-sonnet-5-5"},
        {"type": "result", "is_error": False, "result": '{"a": 1}', "total_cost_usd": cost,
         "duration_ms": 100, "duration_api_ms": 100, "modelUsage": {"claude-sonnet-5-5": {}}},
    ]


def _fake_claude(monkeypatch, tmp_path, events=None, error=None, run_kwargs=None):
    import shutil
    import subprocess
    monkeypatch.setattr(llm, "CLAUDE_LEDGER", tmp_path / "claude.json")
    monkeypatch.setattr(llm, "LEDGER", tmp_path / "openai.json")
    monkeypatch.setattr(llm, "_auth_ok", [{"authMethod": "oauth_token", "_checked_epoch": llm.time.time()}])
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/claude")
    seen = []

    class ClaudePopen:
        def __init__(self, cmd, **kw):
            self.cmd = cmd
            self.returncode = 0
            seen.append(cmd)

        def communicate(self, input=None, timeout=None):
            if run_kwargs is not None:
                run_kwargs.append({"timeout": timeout})
            if error is not None:
                raise error
            return "\n".join(json.dumps(e) for e in (events if events is not None else _claude_stream())), ""

        def kill(self):
            self.returncode = -9

    monkeypatch.setattr(subprocess, "Popen", ClaudePopen)
    return seen


def test_claude_call_reserves_allowance_passes_budget_flag_and_settles(monkeypatch, tmp_path):
    seen = _fake_claude(monkeypatch, tmp_path)
    monkeypatch.setenv("ATLAS_CLAUDE_CALL_ALLOWANCE_USD", "0.25")
    out = llm.claude_call("claude-sonnet", "sys", "hi")
    assert out["json"] == {"a": 1}
    call = seen[-1]
    assert call[call.index("--max-budget-usd") + 1] == "0.25"
    led = json.loads(llm.CLAUDE_LEDGER.read_text())
    assert led["reservations"] == {} and led["calls"] == 1 and led["usd"] == 0.01
    assert led["log"][0]["reserved_usd"] == 0.25


def test_claude_reservation_counts_against_cap_before_launch(monkeypatch, tmp_path):
    _fake_claude(monkeypatch, tmp_path)
    monkeypatch.setattr(llm, "CLAUDE_CAP_USD", 0.50)
    monkeypatch.setenv("ATLAS_CLAUDE_CALL_ALLOWANCE_USD", "0.50")
    llm.CLAUDE_LEDGER.parent.mkdir(parents=True, exist_ok=True)
    llm.CLAUDE_LEDGER.write_text(json.dumps({"usd": 0.01, "calls": 0, "reservations": {}}), encoding="utf-8")
    with pytest.raises(llm.BudgetExceeded, match="allowance"):
        llm.claude_call("claude-sonnet", "sys", "hi")


def test_claude_missing_total_cost_keeps_the_hold_unreconciled(monkeypatch, tmp_path):
    events = _claude_stream()
    del events[1]["total_cost_usd"]
    _fake_claude(monkeypatch, tmp_path, events=events)
    monkeypatch.setenv("ATLAS_CLAUDE_CALL_ALLOWANCE_USD", "0.25")
    out = llm.claude_call("claude-sonnet", "sys", "hi")
    assert out["json"] == {"a": 1}
    assert out["usd"] == 0.0 and out["usd_reserved"] == 0.25 and out["cost_unverified"] is True
    led = json.loads(llm.CLAUDE_LEDGER.read_text())
    reservation = next(iter(led["reservations"].values()))
    assert reservation["status"] == "unreconciled" and reservation["usd"] == 0.25
    assert led["calls"] == 0 and led["usd"] == 0.0


def test_claude_post_send_failure_carries_the_held_amount(monkeypatch, tmp_path):
    _fake_claude(monkeypatch, tmp_path, error=RuntimeError("cli crashed"))
    monkeypatch.setenv("ATLAS_CLAUDE_CALL_ALLOWANCE_USD", "0.25")
    with pytest.raises(RuntimeError, match="cli crashed") as raised:
        llm.claude_call("claude-sonnet", "sys", "hi")
    assert raised.value.attempts == 1
    assert raised.value.usd_settled == 0.0
    assert raised.value.usd_reserved == 0.25
    led = json.loads(llm.CLAUDE_LEDGER.read_text())
    assert next(iter(led["reservations"].values()))["status"] == "unreconciled"


def test_claude_deadline_is_rechecked_after_auth_and_caps_the_prompt_timeout(monkeypatch, tmp_path):
    run_kwargs = []
    _fake_claude(monkeypatch, tmp_path, run_kwargs=run_kwargs)
    clock = type("Clock", (), {"now": 100.0})()

    def monotonic():
        return clock.now

    def slow_auth(exe):
        clock.now += 8.0
        return {"loggedIn": True}

    monkeypatch.setattr(llm.time, "monotonic", monotonic)
    monkeypatch.setattr(llm, "require_claude_subscription", slow_auth)
    end = 110.0
    out = llm.call("claude-sonnet", "sys", "hi", timeout=300, deadline=lambda: end)
    assert out["json"] == {"a": 1}
    assert run_kwargs[-1]["timeout"] == pytest.approx(2.0)


def test_claude_deadline_expiry_before_prompt_releases_the_reservation(monkeypatch, tmp_path):
    run_kwargs = []
    _fake_claude(monkeypatch, tmp_path, run_kwargs=run_kwargs)
    clock = type("Clock", (), {"now": 100.0})()

    def slow_auth(exe):
        clock.now += 11.0
        return {"loggedIn": True}

    monkeypatch.setattr(llm.time, "monotonic", lambda: clock.now)
    monkeypatch.setattr(llm, "require_claude_subscription", slow_auth)
    with pytest.raises(llm.CallTimedOut, match="before the prompt"):
        llm.claude_call("claude-sonnet", "sys", "hi", timeout=300, deadline=lambda: 110.0)
    assert run_kwargs == []
    assert json.loads(llm.CLAUDE_LEDGER.read_text())["reservations"] == {}


def test_claude_reservation_lock_follows_the_claude_ledger_across_processes(tmp_path):
    """One shared Claude ledger stays capped even when the two routes/processes use different OpenAI ledgers."""
    import os
    import subprocess
    import sys
    import textwrap
    from pathlib import Path

    project = Path(__file__).resolve().parents[1]
    child = tmp_path / "reserve_child.py"
    child.write_text(textwrap.dedent("""
        import sys
        import time
        from pathlib import Path

        from atlas import llm, providers

        backend, hold_s, ready_path = sys.argv[1], float(sys.argv[2]), sys.argv[3]
        try:
            if backend == "providers":
                reservation_id, _allowance = providers._reserve_claude_call("claude-opus")
            else:
                reservation_id, _allowance = llm._reserve_claude_call("claude-opus", "probe")
        except llm.BudgetExceeded:
            print("denied", flush=True)
            raise SystemExit(0)
        print("reserved", flush=True)
        Path(ready_path).write_text("ready", encoding="utf-8")
        time.sleep(hold_s)
        if backend == "providers":
            providers._release_claude_reservation(reservation_id)
        else:
            llm._release_claude_reservation(reservation_id)
    """), encoding="utf-8")

    claude_ledger = tmp_path / "shared-claude.json"
    ready_a = tmp_path / "a.ready"
    env_base = os.environ.copy()
    env_base["PYTHONPATH"] = str(project) + os.pathsep + env_base.get("PYTHONPATH", "")
    env_base["ATLAS_CLAUDE_LEDGER"] = str(claude_ledger)
    env_base["ATLAS_CLAUDE_CAP_USD"] = "0.50"
    env_base["ATLAS_CLAUDE_CALL_ALLOWANCE_USD"] = "0.50"

    def spawn(backend, openai_name, hold_s, ready):
        env = dict(env_base)
        env["ATLAS_LEDGER"] = str(tmp_path / openai_name)
        return subprocess.Popen([sys.executable, str(child), backend, str(hold_s), str(ready)],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)

    first = spawn("llm", "openai-a.json", 0.6, ready_a)
    deadline = time.monotonic() + 5
    while not ready_a.exists() and first.poll() is None and time.monotonic() < deadline:
        time.sleep(0.02)
    assert ready_a.exists(), f"first reservation did not start: {first.poll()}"

    second = spawn("providers", "openai-b.json", 0.0, tmp_path / "b.ready")
    second_out, second_err = second.communicate(timeout=10)
    first_out, first_err = first.communicate(timeout=10)

    assert first_out.strip() == "reserved" and first_err == ""
    assert second_out.strip() == "denied", second_out + second_err
    ledger = json.loads(claude_ledger.read_text())
    assert ledger["reservations"] == {}
