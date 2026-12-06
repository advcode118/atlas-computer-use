"""Regression tests for leaf-owned record identity and Compass speed/cost engine contracts."""

import argparse
import json
from pathlib import Path

import pytest

import atlas.compass.plan_cache as plan_cache
from atlas import automap, store
from atlas.compass import cli as compass_cli
from atlas.compass.engine import _COMPUTE_INPUT_FUNCTIONS, DEFAULT_MAX_PARALLEL, PLANNER_SYSTEM, CompassEngine
from atlas.compass.models import GoalSpec, receipt_public_dict
from atlas.compass.site_registry import SiteRegistry
from atlas.contract import ExecutionReceipt


@pytest.fixture()
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
    monkeypatch.setattr(store, "DB_URL", None)
    return tmp_path


@pytest.fixture()
def clean_readonly_automap(monkeypatch):
    def fake_ensure_map(_host, _start_url, **_kwargs):
        return (
            {"version": 1, "base_url": _start_url, "templates": []},
            {"mapped": True, "cost": 0.0, "map_version": 1, "readonly_audit_clean": True},
        )

    monkeypatch.setattr(automap, "ensure_map", fake_ensure_map)


def _cache_files() -> list[Path]:
    root = plan_cache.cache_root()
    return sorted(root.glob("*.json"))


def _identity(url: str, *, param: str = "item", value: str = "42", kind: str = "url_path", locator: str = "42"):
    if kind == "url_path" and "#/" in url:
        kind = "hash_route"
        locator = url.split("#", 1)[1]
    return {
        "schema": plan_cache.RECORD_IDENTITY_SCHEMA,
        "source_url": url,
        "canonical_url": plan_cache.canonical_record_identity_url(url),
        "bindings": [{"param": param, "value": value, "kind": kind, "locator": locator}],
    }


def _receipt(spec, *, output=None, identity=None, evidence_identity=None, final_url=None, requests=None) -> ExecutionReceipt:
    evidence = {
        "requests": requests if requests is not None else [
            {"method": "GET", "url": final_url or spec.start_url, "resource_type": "document"}
        ]
    }
    if evidence_identity is not None:
        evidence["record_identity"] = evidence_identity
    output_value = {"answer": "answer-42"} if output is None else output
    return ExecutionReceipt(
        task_id=spec.id,
        site=spec.site,
        task_kind=spec.task_kind,
        effect_class=spec.effect_class,
        session_id=spec.session_id,
        status="ok",
        verified=True,
        output=output_value,
        output_type="dict" if isinstance(output_value, dict) else "str",
        usd=0.001,
        latency_s=0.1,
        final_url=final_url or spec.start_url,
        evidence=evidence,
        record_identity=identity,
    )


def _forbidden_planner(*_args, **_kwargs):
    raise AssertionError("planner must not run")


def _planner(actions):
    prompts = []

    state = {"calls": 0}
    leaves = [row for row in actions if row.get("type") != "finish"]
    finishes = [row for row in actions if row.get("type") == "finish"]

    def complete(model, system, user, json_schema=None, timeout_s=180):
        state["calls"] += 1
        prompts.append({"system": system, "user": user})
        # Compass turns are causal: finish is emitted after leaf receipts are visible, not repeated
        # beside the already-used leaf ids. This fake therefore splits one declarative plan by turn.
        batch = leaves if state["calls"] == 1 and leaves else finishes
        return {"json": {"actions": batch}, "text": "", "usd": 0.0, "latency_s": 0.0, "attempts": 1}

    complete.state = state

    complete.prompts = prompts
    return complete


def _goal(url: str) -> GoalSpec:
    return GoalSpec(goal=f"Read item 42 at {url} and finish", granted_hosts=["one.test"])


def _create_action_plan(url: str, *, duplicate: bool = False, prefix: str = "make"):
    def make(aid: str):
        return {
            "type": "create_action", "id": aid, "host": "one.test", "start_url": url,
            "task": f"Read item 42 for {aid}", "task_kind": "extract_records", "effect_class": "read_only",
            "output_schema": {"type": "object", "properties": {"answer": {"type": "string"}}},
            "postcondition": "item 42 answer", "params": {"item": "42"},
        }

    first = prefix
    second = f"{prefix}2"
    actions = [make(first)]
    finish_result = {"answer": f"@{first}.output.answer"}
    depends_on = [first]
    if duplicate:
        actions.append(make(second))
        finish_result = {"first": f"@{first}.output.answer", "second": f"@{second}.output.answer"}
        depends_on = [first, second]
    actions.append({"type": "finish", "id": "done", "result": finish_result, "depends_on": depends_on})
    return actions


def _engine(solve, complete, *, registry=None):
    return CompassEngine(complete=complete, solve_step=solve, registry=registry)


def test_record_identity_binding_validation_rejects_row_and_donor_url():
    url = "https://one.test/items/42"
    for kind in ("row", "donor_url"):
        contract = _identity(url, kind=kind, locator="items/42")
        assert plan_cache.validate_record_identity(contract, expected_params={"item": "42"}, final_url=url) is None
        aliased = _identity(url, locator="items/42")
        aliased["bindings"][0]["path"] = kind
        assert plan_cache.validate_record_identity(aliased, expected_params={"item": "42"}, final_url=url) is None


def test_record_identity_rejects_pagination_limit_as_record_binding():
    url = "https://one.test/items?limit=20"
    contract = _identity(url, value="20", kind="url_query", locator="limit")
    assert plan_cache.validate_record_identity(contract, expected_params={"item": "20"}, final_url=url) is None


def test_record_identity_accepts_explicit_non_pagination_query_binding():
    url = "https://one.test/items?limit=20&item=42"
    contract = _identity(url, kind="url_query", locator="item")
    validated = plan_cache.validate_record_identity(contract, expected_params={"item": "42"}, final_url=url)
    assert validated is not None
    assert validated["bindings"][0]["kind"] == "url_query"


def test_duplicate_query_parameter_order_is_preserved_in_identity_comparison():
    left_url = "https://one.test/item?tag=a&item=42&tag=b"
    right_url = "https://one.test/item?tag=b&item=42&tag=a"
    left = _identity(left_url, kind="url_query", locator="item")
    right = _identity(right_url, kind="url_query", locator="item")
    assert plan_cache.record_identity_matches(left, left, expected_params={"item": "42"}, final_url=left_url)
    assert not plan_cache.record_identity_matches(left, right, expected_params={"item": "42"}, final_url=right_url)


def test_stable_hash_route_is_not_stripped_and_replays_when_it_matches():
    url = "https://one.test/#/items/42"
    canonical = plan_cache.canonical_record_identity_url(url)
    assert "#/items/42" in canonical
    pinned = _identity(url, kind="hash_route", locator="/items/42")
    same = _identity(url, kind="hash_route", locator="/items/42")
    changed = _identity("https://one.test/#/items/43", value="43", kind="hash_route", locator="/items/43")
    assert plan_cache.record_identity_matches(pinned, same, expected_params={"item": "42"}, final_url=url)
    assert not plan_cache.record_identity_matches(
        pinned, changed, expected_params={"item": "42"}, final_url="https://one.test/#/items/43"
    )


def test_percent_encoded_hash_route_segment_matches_decoded_runtime_value():
    url = "https://one.test/#/items/Blue%20Moon"
    contract = _identity(url, value="Blue Moon")
    validated = plan_cache.validate_record_identity(
        contract,
        expected_params={"item": "Blue Moon"},
        final_url=url,
    )
    assert validated is not None
    assert validated["bindings"][0]["kind"] == "hash_route"


def test_hash_route_query_is_canonicalized_and_hash_pagination_binding_is_rejected():
    url = "https://one.test/#/items/42?lang=en&tag=a&tag=b"
    canonical = plan_cache.canonical_record_identity_url(url)
    assert canonical == "https://one.test/#/items/42?lang=en&tag=a&tag=b"
    route_binding = _identity(url, kind="hash_route", locator="42")
    assert plan_cache.validate_record_identity(route_binding, expected_params={"item": "42"}, final_url=url) is not None

    limited_url = "https://one.test/#/items?limit=20&item=42"
    pagination = _identity(limited_url, value="20", kind="hash_route", locator="limit")
    assert plan_cache.validate_record_identity(pagination, expected_params={"item": "20"}, final_url=limited_url) is None
    item = _identity(limited_url, kind="hash_route", locator="item")
    assert plan_cache.validate_record_identity(item, expected_params={"item": "42"}, final_url=limited_url) is not None


def test_ordinary_page_anchor_is_dropped_but_hash_routes_are_preserved():
    assert plan_cache.canonical_record_identity_url("https://one.test/items/42#description") == "https://one.test/items/42"
    assert "#/items/42" in plan_cache.canonical_record_identity_url("https://one.test/#/items/42")
    assert "#!/items/42" in plan_cache.canonical_record_identity_url("https://one.test/#!/items/42")


def test_corroborating_bindings_for_same_value_are_accepted_and_conflicts_rejected():
    url = "https://one.test/items/42"
    corroborated = _identity(url)
    corroborated["bindings"].append({"param": "item", "value": "42", "kind": "heading", "locator": "Item 42"})
    validated = plan_cache.validate_record_identity(corroborated, expected_params={"item": "42"}, final_url=url)
    assert validated is not None
    assert [(row["param"], row["kind"]) for row in validated["bindings"]] == [
        ("item", "url_path"), ("item", "heading")
    ]

    conflicted = _identity(url)
    conflicted["bindings"].append({"param": "item", "value": "43", "kind": "heading", "locator": "Item 43"})
    assert plan_cache.validate_record_identity(conflicted, expected_params={"item": "42"}, final_url=url) is None


def test_receipt_public_dict_preserves_record_identity_outside_untrusted_page_evidence():
    contract = _identity("https://one.test/items/42")
    contract["untrusted_extra"] = "drop me"
    receipt = ExecutionReceipt(
        status="ok", verified=True, output={"answer": "42"}, output_type="dict",
        final_url="https://one.test/items/42", evidence={"quote": "42"}, record_identity=contract,
    )
    public = receipt_public_dict(receipt)
    assert public["record_identity"]["schema"] == plan_cache.RECORD_IDENTITY_SCHEMA
    assert "untrusted_extra" not in public["record_identity"]
    assert "record_identity" not in public["evidence"]
    assert public["evidence"]["quote"] == ["42"]


def test_receipt_public_dict_never_promotes_evidence_record_identity():
    receipt = ExecutionReceipt(
        status="ok", verified=True, output={"answer": "42"}, output_type="dict",
        final_url="https://one.test/items/42",
        evidence={"record_identity": _identity("https://one.test/items/42"), "quote": "42"},
    )
    public = receipt_public_dict(receipt)
    assert public["record_identity"] is None
    assert "record_identity" not in public["raw_contract"]
    assert "record_identity" not in public["evidence"]


def _seed_fresh_read_plan(isolated_store, clean_readonly_automap, url, actions):
    calls = []

    def solve(spec, _session, **_kwargs):
        calls.append(spec.task)
        return _receipt(spec, identity=_identity(url), final_url=url)

    result = _engine(solve, _planner(actions)).run(_goal(url))
    assert result.status == "completed", [(x.get("action_id"), x.get("error"), (x.get("receipt") or {}).get("error")) for x in result.traces]
    assert result.metadata["plan_save"] == "saved", result.metadata
    files = _cache_files()
    assert len(files) == 1
    payload = json.loads(files[0].read_text())
    return payload, calls


def test_uncallable_create_action_with_valid_identity_is_cached_as_fresh_read_run_step(
    isolated_store, clean_readonly_automap
):
    url = "http://one.test/items/42"
    payload, calls = _seed_fresh_read_plan(isolated_store, clean_readonly_automap, url, _create_action_plan(url))
    replayed = next(row for row in payload["actions"] if row["id"] == "make")
    assert replayed["type"] == "run_step"
    assert replayed["fresh_read_replay"] is True
    assert replayed["expected_params"] == {"item": "42"}
    assert replayed["pinned_record_identity"]["bindings"][0]["kind"] == "url_path"
    assert calls == ["Read item 42 for make"]


def test_uncallable_create_action_without_identity_remains_ineligible(isolated_store, clean_readonly_automap):
    url = "http://one.test/items/42"

    def solve(spec, _session, **_kwargs):
        return _receipt(spec, final_url=url)

    result = _engine(solve, _planner(_create_action_plan(url))).run(_goal(url))
    assert result.status == "completed"
    assert result.metadata["plan_save"] == "ineligible:create_action_not_callable"
    assert _cache_files() == []


def test_plan_admission_never_promotes_evidence_record_identity(isolated_store, clean_readonly_automap):
    url = "http://one.test/items/42"

    def solve(spec, _session, **_kwargs):
        return _receipt(spec, evidence_identity=_identity(url), final_url=url)

    result = _engine(solve, _planner(_create_action_plan(url))).run(_goal(url))
    assert result.status == "completed"
    assert result.metadata["plan_save"] == "ineligible:create_action_not_callable"
    assert _cache_files() == []


@pytest.mark.parametrize("field", ["kind", "path", "locator"])
@pytest.mark.parametrize("token", ["row", "donor_url"])
def test_plan_admission_rejects_raw_row_or_donor_url_binding_fields(
    isolated_store, clean_readonly_automap, field, token
):
    url = "http://one.test/items/42"
    contract = _identity(url)
    contract["bindings"][0][field] = token

    def solve(spec, _session, **_kwargs):
        return _receipt(spec, identity=contract, final_url=url)

    result = _engine(solve, _planner(_create_action_plan(url))).run(_goal(url))
    assert result.status == "completed"
    assert result.metadata["plan_save"] == "ineligible:create_action_not_callable"
    assert _cache_files() == []


def test_stable_hash_route_cached_fresh_read_replays_without_recall_loss(isolated_store, clean_readonly_automap):
    url = "http://one.test/#/items/42"
    _seed_fresh_read_plan(isolated_store, clean_readonly_automap, url, _create_action_plan(url))
    warm_calls = []

    def solve(spec, _session, **_kwargs):
        warm_calls.append(spec.task)
        return _receipt(spec, identity=_identity(url), final_url=url)

    second = _engine(solve, _forbidden_planner).run(_goal(url))
    assert second.status == "completed"
    assert second.metadata["plan_reuse"] == "hit"
    assert warm_calls == ["Read item 42 for make"]


def test_record_identity_mismatch_falls_back_to_planning(isolated_store, clean_readonly_automap):
    url = "http://one.test/items/42"
    _seed_fresh_read_plan(isolated_store, clean_readonly_automap, url, _create_action_plan(url))
    wrong_url = "http://one.test/items/99"
    solve_calls = []

    def solve(spec, _session, **_kwargs):
        solve_calls.append(spec.task)
        # First physical read is the replay attempt and resolves the wrong record. The fallback's
        # fresh planner-driven read then resolves the correct record.
        current_url = wrong_url if len(solve_calls) == 1 else url
        value = "99" if len(solve_calls) == 1 else "42"
        return _receipt(spec, identity=_identity(current_url, value=value, locator=value), final_url=current_url)

    fallback_complete = _planner(_create_action_plan(url, prefix="fresh"))
    second = _engine(solve, fallback_complete).run(_goal(url))
    assert second.status == "completed"
    assert second.metadata["plan_reuse"] == "fallback"
    assert "different record" in second.metadata["plan_reuse_fallback_reason"]
    assert len(solve_calls) == 2
    assert fallback_complete.state["calls"] >= 1


def test_duplicate_replayed_fresh_reads_bypass_in_run_read_dedupe(isolated_store, clean_readonly_automap):
    url = "http://one.test/items/42"
    _seed_fresh_read_plan(isolated_store, clean_readonly_automap, url, _create_action_plan(url, duplicate=True))
    warm_calls = []

    def solve(spec, _session, **_kwargs):
        warm_calls.append(spec.task)
        return _receipt(spec, identity=_identity(url), final_url=url)

    second = _engine(solve, _forbidden_planner).run(_goal(url))
    assert second.status == "completed"
    assert second.metadata["plan_reuse"] == "hit"
    assert sorted(warm_calls) == ["Read item 42 for make", "Read item 42 for make2"]


def test_batch_write_audit_precedes_record_identity_mismatch_fallback(isolated_store, clean_readonly_automap):
    url = "http://one.test/items/42"
    _seed_fresh_read_plan(isolated_store, clean_readonly_automap, url, _create_action_plan(url, duplicate=True))

    def solve(spec, _session, **_kwargs):
        if spec.task.endswith("make"):
            wrong_url = "http://one.test/items/99"
            return _receipt(spec, identity=_identity(wrong_url, value="99", locator="99"), final_url=wrong_url)
        return _receipt(
            spec,
            identity=_identity(url),
            final_url=url,
            requests=[
                {"method": "GET", "url": url, "resource_type": "document"},
                {"method": "POST", "url": "http://one.test/api/save", "resource_type": "fetch"},
            ],
        )

    second = _engine(solve, _forbidden_planner).run(_goal(url))
    assert second.status == "failed"
    assert second.metadata["plan_reuse"] == "failed"
    assert "write side effect or an incomplete request audit" in (second.reason or ""), (second.reason, second.errors)
    assert "different record" not in (second.reason or "")


def test_turn1_preloaded_site_capabilities_are_in_prompt_and_do_not_touch_network(isolated_store):
    seen = {"inspect": [], "ensure": 0}

    class Registry(SiteRegistry):
        def inspect_site(self, host, **kwargs):
            seen["inspect"].append((host, kwargs))
            return {"host": host, "mapped": True, "map_version": 7, "callable_actions_count": 1}

        def ensure_map(self, *_args, **_kwargs):
            seen["ensure"] += 1
            raise AssertionError("preload must not ensure or network-map a site")

    planner = _planner([{"type": "finish", "id": "done", "result": {"answer": "done"}}])
    engine = CompassEngine(complete=planner, solve_step=lambda *_a, **_k: None, registry=Registry())
    engine.run(GoalSpec(goal="Use http://one.test/ and finish", granted_hosts=["one.test"]))
    assert planner.prompts
    first_context = json.loads(planner.prompts[0]["user"])
    assert "preloaded_site_capabilities" in first_context
    assert first_context["preloaded_site_capabilities"]["one.test"]["map_version"] == 7
    assert seen["ensure"] == 0
    assert all(not kwargs.get("refresh") for _host, kwargs in seen["inspect"])


def test_clean_readonly_automap_does_not_make_plan_save_ineligible(isolated_store, clean_readonly_automap):
    url = "http://one.test/items/42"

    def solve(spec, _session, **_kwargs):
        return _receipt(spec, final_url=url)

    actions = [
        {"type": "run_step", "id": "read", "host": "one.test", "start_url": url,
         "task": "Read item 42", "task_kind": "extract_records", "effect_class": "read_only",
         "postcondition": "answer"},
        {"type": "finish", "id": "done", "result": {"answer": "@read.output.answer"}, "depends_on": ["read"]},
    ]
    result = _engine(solve, _planner(actions)).run(_goal(url))
    assert result.status == "completed"
    assert result.metadata["plan_save"] == "saved"


def test_physical_automap_without_positive_readonly_audit_sets_unaudited_physical_map(isolated_store, monkeypatch):
    def fake_ensure_map(_host, _start_url, **_kwargs):
        return (
            {"version": 1, "base_url": _start_url, "templates": []},
            {"mapped": True, "cost": 0.0, "map_version": 1},
        )

    monkeypatch.setattr(automap, "ensure_map", fake_ensure_map)
    url = "http://one.test/items/42"

    def solve(spec, _session, **_kwargs):
        return _receipt(spec, final_url=url)

    actions = [
        {"type": "ensure_map", "id": "map", "host": "one.test", "start_url": url},
        {"type": "run_step", "id": "read", "host": "one.test", "start_url": url,
         "task": "Read item 42", "task_kind": "extract_records", "effect_class": "read_only",
         "postcondition": "answer", "depends_on": ["map"]},
        {"type": "finish", "id": "done", "result": {"answer": "@read.output.answer"}, "depends_on": ["read"]},
    ]
    engine = _engine(solve, _planner(actions))
    result = engine.run(_goal(url))
    assert result.status == "completed"
    assert engine._unaudited_physical_map is True
    assert result.metadata["plan_save"] == "ineligible:unaudited_physical_map"


class _CustomMappingRegistry:
    def __init__(self):
        self.ensured = []

    def inspect_site(self, host, **_kwargs):
        return {"host": host, "mapped": bool(self.ensured)}

    def ensure_map(self, host, start_url=None, **_kwargs):
        self.ensured.append(host)
        return {"version": 1, "host": host}, {"mapped": True, "readonly_audit_clean": True, "cost": 0.0}


def test_custom_untrusted_mapper_still_fails_closed(isolated_store):
    url = "http://one.test/items/42"
    registry = _CustomMappingRegistry()

    def solve(spec, _session, **_kwargs):
        return _receipt(spec, final_url=url)

    actions = [
        {"type": "ensure_map", "id": "map", "host": "one.test", "start_url": url},
        {"type": "run_step", "id": "read", "host": "one.test", "start_url": url,
         "task": "Read item 42", "task_kind": "extract_records", "effect_class": "read_only",
         "postcondition": "answer", "depends_on": ["map"]},
        {"type": "finish", "id": "done", "result": {"answer": "@read.output.answer"}, "depends_on": ["read"]},
    ]
    result = _engine(solve, _planner(actions), registry=registry).run(_goal(url))
    assert result.status == "completed"
    assert result.metadata["plan_save"] == "ineligible:unaudited_physical_map"


def test_engine_defaults_to_four_way_parallelism_and_explicit_override_wins():
    engine = CompassEngine(complete=lambda *a, **k: ("[]", {}), solve_step=lambda *_a, **_k: None)
    assert engine.max_parallel == 4
    explicit = CompassEngine(complete=lambda *a, **k: ("[]", {}), solve_step=lambda *_a, **_k: None, max_parallel=2)
    assert explicit.max_parallel == 2


def test_cli_max_parallel_default_uses_shared_engine_constant():
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    compass_cli.add_parser(subparsers)
    args = parser.parse_args(["compass", "read item"])
    assert DEFAULT_MAX_PARALLEL == 4
    assert args.max_parallel == DEFAULT_MAX_PARALLEL


def test_planner_contract_includes_compute_normalization_and_binary_helpers():
    assert "re_extract" in _COMPUTE_INPUT_FUNCTIONS
    assert "ascii_hex" in _COMPUTE_INPUT_FUNCTIONS
    assert "preloaded_site_capabilities" in PLANNER_SYSTEM
    assert "date_iso(...)" in PLANNER_SYSTEM
    assert "re_extract(...)" in PLANNER_SYSTEM
    assert "ascii_hex" in PLANNER_SYSTEM
    assert "@calc.output" in PLANNER_SYSTEM
