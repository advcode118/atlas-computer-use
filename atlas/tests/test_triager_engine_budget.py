"""Offline tests for the triager's adaptive monotonic time budget."""
from __future__ import annotations

import time

import pytest

from atlas.contract import ExecutionReceipt
from atlas.triager import triage
from atlas.triager.engine import PLANNER_SYSTEM
from atlas.triager.site_registry import SiteReport


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    fake = FakeClock()
    monkeypatch.setattr(time, "monotonic", fake)
    return fake


def receipt(spec, output=None, *, status="ok", verified=True):
    return ExecutionReceipt(
        task_id=spec.id,
        site=(spec.site or "") + ("#" + spec.auth_state if getattr(spec, "auth_state", None) and getattr(spec, "auth_state", None) != "anon" else ""),
        task_kind=spec.task_kind,
        effect_class=spec.effect_class,
        status=status,
        verified=verified,
        output=output if status == "ok" else None,
        output_type="str" if isinstance(output, str) else "none",
        final_url=spec.start_url,
        session_id=spec.session_id,
        final_text=str(output) if output is not None else "",
        errors=[] if status == "ok" else ["leaf abstained"],
    )


def planner(responses):
    state = {"i": 0}

    def complete(model, system, prompt, json_schema=None, timeout_s=180):
        idx = min(state["i"], len(responses) - 1)
        state["i"] += 1
        return {"json": responses[idx], "text": "", "usd": 0.0, "latency_s": 0.0}

    return complete


def read(action_id, host="one.test", task="read the value"):
    return {
        "type": "run_step",
        "id": action_id,
        "task": task,
        "site": host,
        "start_url": f"http://{host}/",
    }


def ensure_map(action_id, host):
    return {"type": "ensure_map", "id": action_id, "host": host, "start_url": f"http://{host}/"}


STOP = {"type": "abstain", "id": "stop", "result": {"found": False}, "reason": "done testing"}


class ClockRegistry:
    def __init__(self, clock, duration_s: float, *, reused: bool = False):
        self.clock = clock
        self.duration_s = duration_s
        self.reused = reused
        self.calls = []

    def inspect_site(self, host, refresh=False):
        return SiteReport(host=host, mapped=False, base_url=f"http://{host}/")

    def ensure_map(self, host, start_url=None, stale=False):
        self.calls.append((host, start_url, stale))
        self.clock.advance(self.duration_s)
        info = {"mapped": True, "cost": 0.0, "error": None, "external": None}
        if self.reused:
            info["reused"] = True
        return {"site": host, "version": 1}, info


def time_budget(result):
    return result.metadata["time_budget"]


def test_mapping_action_extends_deadline_by_its_duration(clock):
    registry = ClockRegistry(clock, 40.0)
    plans = [
        {"actions": [ensure_map("map", "one.test")]},
        {"actions": [STOP]},
    ]
    result = triage(
        "map one.test",
        complete=planner(plans),
        solve_step=lambda s, m, **k: receipt(s, "unused"),
        registry=registry,
        max_time_s=100.0,
        hard_max_time_s=500.0,
    )
    budget = time_budget(result)
    assert registry.calls == [("one.test", "http://one.test/", False)]
    assert budget["mapping_credit_s"] == pytest.approx(40.0)
    assert budget["final_deadline_offset_s"] == pytest.approx(140.0)
    assert budget["hard_cap_hit"] is False


def test_mapping_credit_is_capped_per_run(clock):
    registry = ClockRegistry(clock, 200.0)
    plans = [
        {"actions": [ensure_map("map-one", "one.test"), ensure_map("map-two", "two.test")]},
        {"actions": [STOP]},
    ]
    result = triage(
        "map one.test and two.test",
        complete=planner(plans),
        solve_step=lambda s, m, **k: receipt(s, "unused"),
        registry=registry,
        max_time_s=100.0,
        hard_max_time_s=1000.0,
        mapping_allowance_s=300.0,
    )
    budget = time_budget(result)
    assert budget["mapping_credit_s"] == pytest.approx(300.0)
    assert budget["final_deadline_offset_s"] == pytest.approx(400.0)


def test_cache_or_reuse_mapping_earns_no_credit(clock):
    registry = ClockRegistry(clock, 40.0, reused=True)
    plans = [
        {"actions": [ensure_map("map", "one.test")]},
        {"actions": [STOP]},
    ]
    result = triage(
        "map one.test",
        complete=planner(plans),
        solve_step=lambda s, m, **k: receipt(s, "unused"),
        registry=registry,
        max_time_s=100.0,
        hard_max_time_s=500.0,
    )
    budget = time_budget(result)
    assert budget["mapping_credit_s"] == 0.0
    assert budget["final_deadline_offset_s"] == pytest.approx(100.0)


def test_verified_progress_extends_deadline_but_cache_reuse_does_not(clock):
    first = {"actions": [read("read")]}

    def solve(spec, model, **kwargs):
        clock.advance(20.0)
        return receipt(spec, f"x:{spec.task}")

    result = triage(
        "read one.test",
        complete=planner([first, {"actions": [
            read("dup"),
            {"type": "finish", "id": "done", "result": {"x": "@dup.output"}, "sources": ["dup"]},
        ]}]),
        solve_step=solve,
        max_time_s=100.0,
        hard_max_time_s=500.0,
        progress_credit_s=45.0,
    )
    assert result.status == "completed"
    budget = time_budget(result)
    assert budget["progress_credit_s"] == pytest.approx(45.0)
    assert budget["final_deadline_offset_s"] == pytest.approx(145.0)
    assert len(result.receipts) == 1, "the second identical read was an in-run cache reuse"


def test_abstained_leaf_earns_no_progress_credit(clock):
    def abstaining_solve(spec, model, **kwargs):
        clock.advance(20.0)
        return receipt(spec, status="abstained", verified=False)

    plans = [
        {"actions": [read("read")]},
        {"actions": [STOP]},
    ]
    result = triage(
        "read one.test",
        complete=planner(plans),
        solve_step=abstaining_solve,
        max_time_s=100.0,
        hard_max_time_s=500.0,
    )
    budget = time_budget(result)
    assert budget["progress_credit_s"] == 0.0
    assert budget["final_deadline_offset_s"] == pytest.approx(100.0)


def test_hard_cap_is_never_exceeded_with_repeated_progress(clock):
    def endless_planner(model, system, prompt, json_schema=None, timeout_s=180):
        idx = int(prompt.count('"type": "run_step"')) + 1
        action = read(f"step-{idx}", task=f"read value {idx}")
        return {"json": {"actions": [action]}, "text": "", "usd": 0.0, "latency_s": 0.0}

    def solve(spec, model, **kwargs):
        clock.advance(30.0)
        return receipt(spec, f"x:{spec.task}")

    result = triage(
        "read one.test",
        complete=endless_planner,
        solve_step=solve,
        max_time_s=100.0,
        hard_max_time_s=160.0,
        progress_credit_s=45.0,
        max_turns=3,
        max_steps=10,
    )
    budget = time_budget(result)
    assert budget["progress_credit_s"] == pytest.approx(45.0 * len(result.receipts))
    assert budget["final_deadline_offset_s"] == pytest.approx(160.0)
    assert budget["hard_cap_hit"] is True


def test_run_with_no_progress_times_out_at_base(clock):
    def slow_planner(model, system, prompt, json_schema=None, timeout_s=180):
        clock.advance(100.0)
        return {"json": {"actions": [STOP]}, "text": "", "usd": 0.0, "latency_s": 0.0}

    result = triage(
        "read one.test",
        complete=slow_planner,
        solve_step=lambda s, m, **k: receipt(s, "unused"),
        max_time_s=100.0,
        hard_max_time_s=500.0,
    )
    assert result.status == "timeout"
    budget = time_budget(result)
    assert budget["base_s"] == pytest.approx(100.0)
    assert budget["mapping_credit_s"] == 0.0
    assert budget["progress_credit_s"] == 0.0
    assert budget["hard_max_time_s"] == pytest.approx(500.0)
    assert budget["final_deadline_offset_s"] == pytest.approx(100.0)
    assert budget["hard_cap_hit"] is False


def test_time_budget_metadata_is_recorded(clock):
    result = triage(
        "read one.test",
        complete=planner([{"actions": [read("read")]}, {"actions": [STOP]}]),
        solve_step=lambda s, m, **k: receipt(s, "x"),
        max_time_s=100.0,
        hard_max_time_s=500.0,
    )
    assert set(time_budget(result)) == {
        "base_s",
        "mapping_credit_s",
        "progress_credit_s",
        "hard_max_time_s",
        "final_deadline_offset_s",
        "hard_cap_hit",
    }


def test_planner_prompt_documents_field_types():
    assert "field_types" in PLANNER_SYSTEM
    assert '"amount":"number"' in PLANNER_SYSTEM
