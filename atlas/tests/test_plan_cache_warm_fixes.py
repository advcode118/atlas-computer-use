"""Regression tests for Compass warm plan reuse and action-catalog identity."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from atlas import store  # noqa: E402
from atlas.contract import ExecutionReceipt, output_contract_key  # noqa: E402
from atlas.compass import actions_api, plan_cache  # noqa: E402
from atlas.compass.actions_api import _binding_for  # noqa: E402
from atlas.compass.engine import triage  # noqa: E402
from atlas.compass.site_registry import SiteReport  # noqa: E402


@pytest.fixture
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setenv("ATLAS_PLAN_CACHE_DIR", str(tmp_path / "plans"))
    return tmp_path


class FakeRegistry:
    def inspect_site(self, host, refresh=False):
        return SiteReport(host=host, mapped=True, map_version=1, base_url="http://" + host + "/")

    def ensure_map(self, host, start_url=None, stale=False):
        return {"site": host, "version": 1}, {
            "mapped": True, "cached": True, "cost": 0.0, "error": None, "external": None,
        }


def planner(responses):
    state = {"i": 0, "calls": 0}

    def complete(*args, **kwargs):
        state["calls"] += 1
        response = responses[min(state["i"], len(responses) - 1)]
        state["i"] += 1
        return {"json": response, "text": "", "usd": 0.0, "latency_s": 0.0, "attempts": 1}

    complete.state = state
    return complete


def receipt(spec, output="answer", calls=0.0):
    return ExecutionReceipt(
        task_id=spec.id, site=spec.site or "", task_kind=spec.task_kind, effect_class=spec.effect_class,
        status="ok", verified=True, output=output, output_type="str", final_url=spec.start_url,
        final_text=output, llm_calls=calls,
        evidence={"requests": [{"method": "GET", "url": spec.start_url or "http://one.test/"}]},
    )


def activate_map(site):
    version = store.save(site, {
        "host": site, "base_url": "http://" + site + "/", "templates": [], "connectors": [], "pages": [],
    }, None, [], 0.0, status="candidate")
    store.activate(site, version, reason="test")
    return version


def seed_shape(tmp_path, site, shape_text, task, slots, *, name="shape", output_schema=None):
    script = tmp_path / f"{name}.py"
    script.write_text("def run(page, params):\n    return params\n", encoding="utf-8")
    contract = {"task_kind": "extract_value", "effect_class": "read_only", "start_url": "http://" + site + "/"}
    if output_schema is not None:
        contract["output_schema"] = output_schema
    key = store.save_shape(site, shape_text, None, slots, str(script), {"kind": "str"}, task,
                           step_contract=contract)
    assert key
    return key


def test_plan_cache_key_canonicalizes_equivalent_scope_spellings(isolated_store):
    key_a = plan_cache.make_key(
        "read the fact", hosts=["Example.COM", "https://example.com:443/path"],
        auth_states=["anon", "anon"], commit_approved=False, reads_unrestricted=False,
    )
    key_b = plan_cache.make_key(
        "read the fact", hosts={"example.com"}, auth_states={"anon"},
        commit_approved=False, reads_unrestricted=False,
    )
    assert key_a == key_b
    assert key_a["scope"]["hosts"] == ["example.com"]


def test_plan_cache_key_does_not_merge_invalid_or_distinct_authorities(isolated_store):
    invalid = plan_cache.make_key("g", hosts=["not a host with spaces"], auth_states=[],
                                  commit_approved=False, reads_unrestricted=False)
    missing = plan_cache.make_key("g", hosts=[], auth_states=[], commit_approved=False,
                                  reads_unrestricted=False)
    assert invalid != missing
    http = plan_cache.make_key("g", hosts=["example.com:80"], auth_states=[], commit_approved=False,
                               reads_unrestricted=False)
    bare = plan_cache.make_key("g", hosts=["example.com"], auth_states=[], commit_approved=False,
                               reads_unrestricted=False)
    assert http != bare
    stateful = plan_cache.make_key("g", hosts=["example.com#user"], auth_states=[], commit_approved=False,
                                   reads_unrestricted=False)
    assert stateful != bare


def test_plan_cache_key_keeps_unicode_composition_spellings_distinct(isolated_store):
    decomposed = plan_cache.make_key(
        "cafe\u0301", hosts=["one.test"], auth_states=[], commit_approved=False,
        reads_unrestricted=False,
    )
    composed = plan_cache.make_key(
        "caf\u00e9", hosts=["one.test"], auth_states=[], commit_approved=False,
        reads_unrestricted=False,
    )
    assert decomposed["goal"] == "cafe\u0301"
    assert composed["goal"] == "caf\u00e9"
    assert decomposed != composed
    assert plan_cache.key_digest(decomposed) != plan_cache.key_digest(composed)

    spaced = plan_cache.make_key(
        "  cafe\u0301\t", hosts=["one.test"], auth_states=[], commit_approved=False,
        reads_unrestricted=False,
    )
    assert spaced == decomposed


def test_binding_selection_prefers_the_matching_output_contract():
    shape = {"key": "shape1", "example_task": "read answer"}
    rows = [
        {"shape_key": "shape1", "task_key": "read answer", "contract_key": "wrong", "answer_sig": {"kind": "str"}},
        {"shape_key": "shape1", "task_key": "other task", "contract_key": "right", "answer_sig": {"kind": "obj"}},
    ]
    assert _binding_for(shape, rows)["contract_key"] == "wrong"
    assert _binding_for(shape, rows, contract_key="right")["contract_key"] == "right"


def test_binding_selection_fails_closed_when_the_explicit_contract_has_no_match():
    shape = {"key": "shape1", "example_task": "read answer"}
    rows = [
        {"shape_key": "shape1", "task_key": "read answer", "contract_key": "wrong",
         "answer_sig": {"kind": "str", "_start_url": "http://wrong.test/"}},
    ]
    assert _binding_for(shape, rows, contract_key="missing") == {}
    assert _binding_for(shape, rows, contract_key="wrong")["contract_key"] == "wrong"


def test_action_signature_contract_key_and_scalar_schema_never_come_from_a_mismatched_binding():
    output_schema = {"type": "string"}
    contract = {
        "task_kind": "extract_value",
        "effect_class": "read_only",
        "output_schema": output_schema,
        "start_url": "http://one.test/chair",
    }
    expected_key = output_contract_key({
        "task": "read the price for chair",
        "task_kind": "extract_value",
        "effect_class": "read_only",
        "output_schema": output_schema,
    })
    shape = {
        "key": "shape1",
        "shape": "read the price for {item}",
        "example_task": "read the price for chair",
        "slots": {"item": "chair"},
        "fixed": {},
        "answer_sig": {"kind": "number"},
        "step_contract": contract,
        "uses": 0,
        "fails": 0,
    }
    mismatched = {
        "shape_key": "shape1",
        "task_key": "read the price for chair",
        "contract_key": "mismatched-contract",
        "answer_sig": {"kind": "obj", "_start_url": "http://wrong.test/"},
    }

    sig = actions_api.signature_from_shape("one.test", shape, bindings=[mismatched])

    assert sig is not None
    assert sig["contract_key"] == expected_key
    assert sig["contract_key"] != "mismatched-contract"
    assert sig["output"] == {"type": "string", "fields": {}}
    assert sig["start_url_template"] == "http://one.test/chair"


def test_exact_action_lookup_is_not_truncated_by_the_planner_catalog_cap(isolated_store, tmp_path):
    site = "one.test"
    activate_map(site)
    ids = []
    for index in range(21):
        task = f"read the price for chair {index}"
        key = seed_shape(tmp_path, site, "read the price for {item} " + str(index), task,
                         {"item": f"chair {index}"}, name=f"shape_{index}")
        ids.append(actions_api.action_id_for(site, key))

    planner_catalog = actions_api.action_signatures(site)
    assert len(planner_catalog) == actions_api.MAX_ACTIONS_PER_HOST
    missing = [action_id for action_id in ids if actions_api.find_action(site, action_id)[0] is None]
    assert missing == []


def test_base_signature_exposes_canonical_donor_params_and_start_url(isolated_store, tmp_path):
    site = "one.test"
    activate_map(site)
    task = "read the price for chair"
    key = seed_shape(tmp_path, site, "read the price for {item}", task, {"item": "chair"})
    sig = actions_api.find_action(site, actions_api.action_id_for(site, key))[0]
    assert sig is not None
    assert sig["canonical_example_params"] == {"item": "chair"}
    assert sig["shape_example_params"] == {"item": "chair"}
    assert sig["example_task"] == task
    assert sig["start_url_template"] == "http://one.test/"


def test_create_action_cached_plan_replays_exact_leaf_contract_with_zero_llm_calls(isolated_store, tmp_path):
    site = "one.test"
    activate_map(site)
    schema = {"type": "string"}
    create = {"actions": [
        {"type": "create_action", "id": "make", "site": site, "start_url": "http://one.test/chair",
         "task": "read the price for chair", "task_kind": "extract_value", "output_schema": schema,
         "params": {"item": "chair"}},
        {"type": "finish", "id": "done", "result": {"answer": "@make.output"},
         "depends_on": ["make"], "sources": ["make"]},
    ]}
    seen = []

    def solve(spec, model, **kwargs):
        contract_key = output_contract_key(spec)
        was_indexed = bool(store.indexed_task(spec.site, spec.task, contract_key))
        if not was_indexed and spec.id == "make":
            script = tmp_path / "created.py"
            script.write_text("def run(page, params):\n    return params\n", encoding="utf-8")
            contract = {"task_kind": spec.task_kind, "effect_class": spec.effect_class,
                        "start_url": spec.start_url, "output_schema": dict(spec.output_schema or {})}
            key = store.save_shape(spec.site, "read the price for {item}", None, {"item": "chair"},
                                   str(script), {"kind": "str"}, spec.task, step_contract=contract)
            assert key
            store.index_task(spec.site, spec.task, key, {"item": "chair"},
                             {"kind": "str", "_start_url": spec.start_url}, contract_key=contract_key)
        indexed = bool(store.indexed_task(spec.site, spec.task, contract_key))
        seen.append({
            "id": spec.id, "task": spec.task, "start_url": spec.start_url,
            "output_schema": dict(spec.output_schema or {}), "contract_key": contract_key,
            "forced_params": dict(getattr(spec, "forced_params", None) or {}),
            "shape_id": kwargs.get("shape_id"), "indexed": indexed,
        })
        return receipt(spec, calls=0.0 if was_indexed else 2.0)

    goal = "make a reusable price action and report the answer"
    first = triage(goal, complete=planner([create]), solve_step=solve, registry=FakeRegistry())
    assert first.status == "completed", first.reason
    assert first.metadata.get("plan_save") == "saved"

    cold = next(row for row in seen if row["id"] == "make")

    def forbidden_planner(*args, **kwargs):
        raise AssertionError("warm replay must not call the planner")

    second = triage(goal, complete=forbidden_planner, solve_step=solve, registry=FakeRegistry())
    assert second.status == "completed", second.reason
    assert second.metadata.get("plan_reuse") == "hit"
    assert second.leaf_llm_calls == 0.0

    warm = next(row for row in seen if row["id"].startswith("planreplay"))
    assert warm["task"] == cold["task"]
    assert warm["start_url"] == cold["start_url"]
    assert warm["output_schema"] == cold["output_schema"]
    assert warm["contract_key"] == cold["contract_key"]
    assert warm["forced_params"] == {"item": "chair"}
    assert warm["shape_id"]
    assert warm["indexed"] is True

    plan_files = list((isolated_store / "plans").glob("*.json"))
    assert len(plan_files) == 1
    payload = json.loads(plan_files[0].read_text(encoding="utf-8"))
    cached = next(action for action in payload["actions"] if action["type"] == "call_action")
    assert cached["params"] == {"item": "chair"}
