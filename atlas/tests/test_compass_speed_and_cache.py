"""Regression tests for Compass mapping concurrency, plan-cache replay, and compute ergonomics."""

import threading
import time

import pytest

from atlas import automap, store
from atlas.compass.compute import evaluate, evaluate_with_provenance
from atlas.compass.engine import CompassEngine, triage
from atlas.compass.models import GoalSpec
from atlas.compass.site_registry import SiteRegistry
from atlas.contract import ExecutionReceipt, StepSpec


@pytest.fixture
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
    monkeypatch.setattr(store, "DB_URL", None)
    return tmp_path


def planner_response(actions):
    return {"json": {"actions": actions}, "text": "", "usd": 0.0, "latency_s": 0.0, "attempts": 1}


def make_receipt(spec, output):
    return ExecutionReceipt(
        task_id=spec.id,
        site=spec.site or "",
        task_kind=spec.task_kind,
        effect_class=spec.effect_class,
        status="ok",
        verified=True,
        output=output,
        output_type="str",
        final_url=spec.start_url,
        session_id=spec.session_id,
        final_text=str(output),
        errors=[],
        evidence={"requests": [{"method": "GET", "url": spec.start_url or "http://one.test/"}]},
    )


class MappedReport:
    host = "one.test"
    error = None

    def to_dict(self):
        return {"host": "one.test", "mapped": True, "map_version": 1}


class MappedRegistry:
    def inspect_site(self, host, refresh=False):
        return MappedReport()

    def ensure_map(self, host, start_url=None, stale=False, **kwargs):
        return {"version": 1}, {"mapped": True, "reused": True, "map_version": 1}


def test_compute_string_helper_ergonomics():
    assert evaluate('strip(x, chars="xy")', {"x": "xxyabcxyx"}) == "abc"
    assert evaluate('lstrip(x, chars="0")', {"x": "00120"}) == "120"
    assert evaluate('rstrip(x, chars="/")', {"x": "a/b//"}) == "a/b"
    assert evaluate('removeprefix(x, "v")', {"x": "v1.2"}) == "1.2"
    assert evaluate('removesuffix(x, ".zip")', {"x": "release.zip"}) == "release"
    assert evaluate('startswith(x, "v")', {"x": "v1.2"}) is True
    assert evaluate('endswith(x, ".zip")', {"x": "release.zip"}) is True
    assert evaluate("get(xs, 1)", {"xs": ["a", "b"]}) == "b"
    assert evaluate('replace(x, "a", "", count=1)', {"x": "aaa"}) == "aa"


def test_fstring_template_text_does_not_become_a_goal_label():
    increased = evaluate_with_provenance(
        'f"increased by {diff}"',
        {"diff": "3"},
        input_provenance={"diff": "G"},
        goal_text="did the count increase?",
    )
    assert increased.value == "increased by 3"
    assert increased.provenance == "G"

    days = evaluate_with_provenance(
        'f"{days} days"',
        {"days": "3"},
        input_provenance={"days": "G"},
        goal_text="how many days elapsed?",
    )
    assert days.value == "3 days"
    assert days.provenance == "G"


def test_targetless_extract_records_still_has_read_target_identity():
    engine = CompassEngine(complete=lambda *a, **k: None, solve_step=lambda *a, **k: None, registry=MappedRegistry())
    spec = StepSpec(
        id="rows",
        task="extract all release rows from the index table",
        site="one.test",
        start_url="http://one.test/releases",
        task_kind="extract_records",
        effect_class="read_only",
    )
    first = engine._read_target_key(spec)
    assert first is not None
    spec.task = "extract every row shown in the release index table"
    assert engine._read_target_key(spec) == first


class ParallelMapRegistry:
    def __init__(self):
        self.active = 0
        self.max_active = 0
        self.lock = threading.Lock()

    def inspect_site(self, host, refresh=False):
        return type("Report", (), {
            "host": host,
            "error": None,
            "to_dict": lambda self: {"host": host, "mapped": False},
        })()

    def ensure_map(self, host, start_url=None, stale=False, **kwargs):
        with self.lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        time.sleep(0.04)
        with self.lock:
            self.active -= 1
        return {"version": 1}, {"mapped": True, "map_version": 1, "cost": 0.0}


def test_independent_ensure_maps_run_concurrently():
    responses = [
        {"type": "ensure_map", "id": "map-a", "host": "alpha.example.com"},
        {"type": "ensure_map", "id": "map-b", "host": "beta.example.com"},
    ]

    def complete(model, system, prompt, json_schema=None, timeout_s=180, **kwargs):
        if not getattr(complete, "used", False):
            complete.used = True
            return planner_response(responses)
        return planner_response([{"type": "abstain", "id": "stop", "result": None, "reason": "mapping complete"}])

    registry = ParallelMapRegistry()
    engine = CompassEngine(complete=complete, solve_step=lambda *a, **k: None, registry=registry, max_parallel=2)
    result = engine.run("map alpha.example.com and beta.example.com")

    assert result.status == "abstained"
    assert registry.max_active == 2
    assert [trace.status for trace in engine.traces[:2]] == ["ok", "ok"]


def test_turn_one_prompt_contains_preinjected_site_inventory():
    prompts = []

    class Registry:
        def inspect_site(self, host, refresh=False):
            return type("Report", (), {
                "host": host,
                "error": None,
                "to_dict": lambda self: {"host": host, "mapped": True, "map_version": 7},
            })()

        def ensure_map(self, host, start_url=None, stale=False, **kwargs):
            raise AssertionError("inventory test must not map")

    def complete(model, system, prompt, json_schema=None, timeout_s=180, **kwargs):
        prompts.append(prompt)
        return planner_response([{"type": "abstain", "id": "stop", "result": None, "reason": "enough evidence"}])

    engine = CompassEngine(complete=complete, solve_step=lambda *a, **k: None, registry=Registry())
    result = engine.run(GoalSpec("check example.com", max_abstain_audits=0))

    assert result.status == "abstained"
    assert len(prompts) == 1
    assert '"site_inventory"' in prompts[0]
    assert '"example.com"' in prompts[0]
    assert '"map_version": 7' in prompts[0]


def test_abstain_withhold_is_fail_closed_but_preserves_original_reason():
    def complete(model, system, prompt, json_schema=None, timeout_s=180, **kwargs):
        return planner_response([{
            "type": "abstain",
            "id": "stop",
            "result": {"answer": "invented"},
            "reason": "the requested evidence was unavailable",
        }])

    engine = CompassEngine(complete=complete, solve_step=lambda *a, **k: None, registry=MappedRegistry())
    result = engine.run("answer the question")

    assert result.status == "abstained"
    assert result.result is None
    assert "the requested evidence was unavailable" in result.reason
    assert "withheld" in result.reason
    assert "ungrounded" in result.metadata["payload_withheld_reason"]


def test_clean_automap_first_contact_plan_is_saved_and_replayed(isolated_store, monkeypatch):
    mapped = []

    def fake_automap(site, start_url, mapper=None, log=lambda *a: None, force=False, allowed_hosts=None):
        mapped.append(site)
        return {"version": 1, "host": site}, {"mapped": True, "map_version": 1, "cost": 0.0, "readonly_audit_clean": True}

    monkeypatch.setattr(automap, "ensure_map", fake_automap)
    plan = {"actions": [
        {"type": "ensure_map", "id": "map", "host": "alpha.example.com"},
        {"type": "run_step", "id": "read", "task": "read answer", "site": "alpha.example.com",
         "start_url": "http://alpha.example.com/"},
        {"type": "finish", "id": "done", "result": {"answer": "@read.output"},
         "depends_on": ["read"], "sources": ["read"]},
    ]}

    def complete(model, system, prompt, json_schema=None, timeout_s=180, **kwargs):
        return planner_response(plan["actions"])

    def solve(spec, model, **kwargs):
        return make_receipt(spec, "answer")

    first = triage("get answer from alpha.example.com", complete=complete, solve_step=solve,
                   registry=SiteRegistry())
    assert first.status == "completed"
    assert first.metadata["plan_reuse"] == "miss"
    assert first.metadata["plan_save"] == "saved"
    assert mapped == ["alpha.example.com"]

    def forbidden_planner(*args, **kwargs):
        raise AssertionError("planner must not be called on a plan-cache hit")

    second = triage("get answer from alpha.example.com", complete=forbidden_planner, solve_step=solve,
                    registry=SiteRegistry())
    assert second.status == "completed"
    assert second.result == first.result
    assert second.planner_calls == 0
    assert second.metadata["plan_reuse"] == "hit"


def fresh_output_plan(expression='f"increased by {x}"'):
    return [
        {"type": "run_step", "id": "read", "task": "read increase", "site": "one.test",
         "start_url": "http://one.test/"},
        {"type": "compute", "id": "calc", "expression": expression,
         "inputs": {"x": "@read.output"}, "depends_on": ["read"]},
        {"type": "finish", "id": "done", "result": {"summary": "@calc.output"},
         "depends_on": ["calc"], "sources": ["calc"]},
    ]


def test_replay_accepts_changed_leaf_output_when_downstream_uses_exact_reference(isolated_store):
    outputs = ["3", "4"]

    def complete(model, system, prompt, json_schema=None, timeout_s=180, **kwargs):
        return planner_response(fresh_output_plan())

    def solve(spec, model, **kwargs):
        return make_receipt(spec, outputs.pop(0))

    first = triage("how much did one.test increase?", complete=complete, solve_step=solve,
                   registry=MappedRegistry())
    assert first.status == "completed"
    assert first.result == {"summary": "increased by 3"}

    outputs.append("4")

    def forbidden_planner(*args, **kwargs):
        raise AssertionError("planner must not be called for reference-only downstream replay")

    second = triage("how much did one.test increase?", complete=forbidden_planner, solve_step=solve,
                    registry=MappedRegistry())
    assert second.status == "completed"
    assert second.result == {"summary": "increased by 4"}
    assert second.metadata["plan_reuse"] == "hit"


def test_replay_rejects_changed_leaf_output_when_cached_step_embeds_stale_literal(isolated_store):
    outputs = ["3", "4", "4"]
    planner_calls = {"count": 0}

    def complete(model, system, prompt, json_schema=None, timeout_s=180, **kwargs):
        planner_calls["count"] += 1
        return planner_response(fresh_output_plan('f"increased by {x} from 3"'))

    def solve(spec, model, **kwargs):
        return make_receipt(spec, outputs.pop(0))

    first = triage("how much did one.test increase?", complete=complete, solve_step=solve,
                   registry=MappedRegistry())
    assert first.status == "completed"

    second = triage("how much did one.test increase?", complete=complete, solve_step=solve,
                    registry=MappedRegistry())
    assert second.status == "completed"
    assert second.metadata["plan_reuse"] == "fallback"
    assert "output changed" in second.metadata["plan_reuse_fallback_reason"]
    assert planner_calls["count"] == 2


def test_read_target_identity_separates_different_requested_fields_but_not_rephrasings():
    engine = CompassEngine(complete=lambda *a, **k: None, solve_step=lambda *a, **k: None, registry=MappedRegistry())

    def spec(task, fields):
        return StepSpec(id="facts", task=task, site="one.test", start_url="http://one.test/airport/KJFK",
                        task_kind="extract_value", effect_class="read_only",
                        output_schema={"type": "object", "properties": {f: {"type": "string"} for f in fields}})

    full = engine._read_target_key(spec("extract all airport facts", ["name", "elevation", "runways"]))
    rephrased = engine._read_target_key(spec("read every airport fact on the page", ["runways", "elevation", "name"]))
    smaller = engine._read_target_key(spec("extract the airport elevation", ["elevation"]))
    assert full == rephrased
    assert smaller != full


def test_year_first_english_dates_parse():
    from atlas.compass.compute import date_iso
    assert date_iso("2024 Apr 08") == "2024-04-08"
    assert date_iso("2017 August 21") == "2017-08-21"
