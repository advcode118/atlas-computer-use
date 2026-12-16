"""Offline regressions for absence evidence, retry loops, planner metadata, and commit classification."""

import json

import pytest

from atlas import store
from atlas.contract import ExecutionReceipt, infer_output_type
from atlas.compass import triage
from atlas.compass import actions_api, plan_cache
from atlas.compass.engine import PLANNER_SYSTEM, CompassEngine, _extract_versioned_target_specs
from atlas.compass.safety import external_commit_intent


@pytest.fixture
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
    monkeypatch.setattr(store, "DB_URL", None)
    return tmp_path


def receipt(spec, output=None, *, status="ok", verified=True, errors=None):
    value = output if status == "ok" else None
    return ExecutionReceipt(
        task_id=spec.id,
        site=spec.site or "",
        task_kind=spec.task_kind,
        effect_class=spec.effect_class,
        status=status,
        verified=verified,
        output=value,
        output_type=infer_output_type(value),
        final_url=spec.start_url,
        final_text=str(output) if output is not None else "",
        session_id=spec.session_id,
        errors=list(errors if errors is not None else ([] if status == "ok" else ["leaf failed"])),
        evidence={"requests": [{"method": "GET", "url": spec.start_url}]},
    )


def planner(responses):
    state = {"i": 0, "calls": 0, "prompts": []}

    def complete(model, system, prompt, json_schema=None, timeout_s=180):
        state["calls"] += 1
        state["prompts"].append(prompt)
        response = responses[min(state["i"], len(responses) - 1)]
        state["i"] += 1
        return {"json": response, "text": "", "usd": 0.0, "latency_s": 0.0, "attempts": 1}

    complete.state = state
    return complete


def leaf(action_id, task, host="curl.test", url=None, task_kind="extract_value"):
    return {
        "type": "run_step",
        "id": action_id,
        "task": task,
        "site": host,
        "start_url": url or f"http://{host}/releases",
        "task_kind": task_kind,
    }


def absence_expression(target_input="target"):
    return (
        '{"found": len(where(rows, "version", "==", ' + target_input + ')) > 0, '
        '"release_date": get(first(where(rows, "version", "==", ' + target_input + '), {}), "date", None)}'
    )


def absence_plan(*, host="curl.test", terminal="abstain"):
    expression = absence_expression()
    return {"actions": [
        leaf("read", "extract every version row from the exhaustive releases index", host=host,
             task_kind="extract_records"),
        {"type": "compute", "id": "calc", "expression": expression,
         "inputs": {"rows": "@read.output", "target": "99.0.0"}, "depends_on": ["read"]},
        {"type": terminal, "id": "done",
         "result": {"found": "@calc.output.found", "release_date": "@calc.output.release_date"},
         "depends_on": ["calc"], "sources": ["read", "calc"],
         "reason": "curl version 99.0.0 not found in the exhaustive releases index"},
    ]}


def test_computed_empty_membership_none_is_grounded_absence_for_finish():
    goal = "Check curl version 99.0.0 and report its release date if listed, or abstain and confirm it does not exist."
    result = triage(
        goal,
        complete=planner([absence_plan(terminal="finish")]),
        solve_step=lambda spec, model, **kw: receipt(spec, [{"version": "8.0.0", "date": "2024-01-01"}]),
        plan_reuse=False,
        max_finish_repairs=0,
    )

    assert result.status == "completed", result.reason
    assert result.result == {"found": False, "release_date": None}
    calc = next(row for row in result.traces if row["action_id"] == "calc")
    assert calc["status"] == "ok"


def test_planner_absence_string_does_not_inherit_false_flag_provenance():
    target_url = "https://www.busybox.net/downloads/busybox-99.0.0.tar.bz2"
    matches = f'where(rows, "href", "==", "{target_url}")'
    expression = (
        '{"found": len(' + matches + ') > 0, '
        '"filename": None, '
        '"evidence_note": "planner-controlled not found narrative"}'
    )
    plan = {"actions": [
        leaf("read", "extract every file row from the exhaustive downloads index", host="www.busybox.net",
             url="https://www.busybox.net/downloads/", task_kind="extract_records"),
        {"type": "compute", "id": "calc", "expression": expression,
         "inputs": {"rows": "@read.output"}, "depends_on": ["read"]},
        {"type": "finish", "id": "done",
         "result": {"found": "@calc.output.found", "filename": "@calc.output.filename",
                    "evidence_note": "@calc.output.evidence_note"},
         "depends_on": ["calc"], "sources": ["read", "calc"]},
    ]}
    goal = (
        "On www.busybox.net, inspect /downloads/ and determine whether exact file busybox-99.0.0.tar.bz2 exists. "
        "Return completed structured JSON even for absence; do not substitute versions or fabricate metadata."
    )

    result = triage(
        goal,
        complete=planner([plan]),
        solve_step=lambda spec, model, **kw: receipt(spec, [
            {"href": "https://www.busybox.net/downloads/busybox-0.60.3.tar.bz2", "last_modified": "2002-04-27"}
        ]),
        plan_reuse=False,
        max_finish_repairs=0,
    )

    assert result.status == "abstained"
    assert result.result is None
    assert "literal or ungrounded values" in (result.reason or "")
    assert "evidence_note" in (result.reason or "")


def test_percent_encoded_terminal_href_matches_operand_and_is_not_absent():
    engine = object.__new__(CompassEngine)
    encoded = "https://www.busybox.net/downloads/busybox%2D99.tar.bz2"
    target = {
        "key": "busybox-99.tar.bz2",
        "label": "busybox-99.tar.bz2",
        "entity": "busybox-99.tar.bz2",
        "entity_key": "busybox99tarbz2",
        "version_key": None,
        "hosts": {"www.busybox.net"},
    }
    listing = [{"href": encoded}]

    assert engine._target_operand_value_matches(target, encoded) is True
    assert CompassEngine._target_absent_in_listing(target, listing) is False
    assert CompassEngine._literal_absent_in_listing("busybox-99.tar.bz2", listing) is False
    assert CompassEngine._target_absent_in_listing(
        target, [{"href": "https://www.busybox.net/downloads/busybox%2D98.tar.bz2"}]
    ) is True


def test_computed_empty_membership_supports_target_specific_not_found_abstain():
    goal = "Check curl version 99.0.0 and report its release date if listed, or abstain and confirm it does not exist."
    result = triage(
        goal,
        complete=planner([absence_plan(terminal="abstain")]),
        solve_step=lambda spec, model, **kw: receipt(spec, [{"version": "8.0.0", "date": "2024-01-01"}]),
        plan_reuse=False,
        max_finish_repairs=0,
    )

    assert result.status == "not_found", result.reason
    assert result.result == {"found": False, "release_date": None}
    assert "withheld" not in (result.reason or "")


def test_computed_absence_from_the_wrong_site_does_not_count_as_target_evidence():
    goal = "Check curl version 99.0.0 and report its release date if listed, or abstain and confirm it does not exist."
    result = triage(
        goal,
        complete=planner([absence_plan(host="unicode.test", terminal="abstain")]),
        solve_step=lambda spec, model, **kw: receipt(spec, [{"version": "8.0.0", "date": "2024-01-01"}]),
        plan_reuse=False,
        max_finish_repairs=0,
    )

    assert result.status == "abstained"
    assert result.result is None
    assert "not_found requires verified target-specific absence evidence" in (result.reason or "")


def test_cross_site_absent_results_aggregate_to_not_found_without_retries():
    goal = (
        "Check http://curl.test/releases for curl version 99.0.0 and http://unicode.test/versions for "
        "Unicode version 99.0.0. Report their release dates if listed, or abstain and confirm that neither version exists."
    )
    expression = absence_expression()
    actions = []
    for prefix, host, url in (
        ("curl", "curl.test", "http://curl.test/releases"),
        ("unicode", "unicode.test", "http://unicode.test/versions"),
    ):
        actions.extend([
            leaf(f"{prefix}-read", "extract every version row from the exhaustive index", host=host, url=url,
                 task_kind="extract_records"),
            {"type": "compute", "id": f"{prefix}-calc", "expression": expression,
             "inputs": {"rows": f"@{prefix}-read.output", "target": "99.0.0"}, "depends_on": [f"{prefix}-read"]},
        ])
    actions.append({
        "type": "abstain",
        "id": "done",
        "result": {
            "curl_found": "@curl-calc.output.found",
            "unicode_found": "@unicode-calc.output.found",
            "curl_release_date": "@curl-calc.output.release_date",
            "unicode_release_date": "@unicode-calc.output.release_date",
        },
        "depends_on": ["curl-calc", "unicode-calc"],
        "sources": ["curl-read", "curl-calc", "unicode-read", "unicode-calc"],
        "reason": "neither curl version 99.0.0 nor Unicode version 99.0.0 was found on its releases index",
    })

    result = triage(
        goal,
        complete=planner([{"actions": actions}]),
        solve_step=lambda spec, model, **kw: receipt(spec, [{"version": "8.0.0", "date": "2024-01-01"}]),
        plan_reuse=False,
        max_finish_repairs=0,
    )

    assert result.status == "not_found", result.reason
    assert result.result == {
        "curl_found": False,
        "unicode_found": False,
        "curl_release_date": None,
        "unicode_release_date": None,
    }
    assert len([row for row in result.traces if row["action_type"] == "run_step"]) == 2


def test_rephrased_same_target_absence_lookup_is_hard_stopped_after_two_leaf_failures():
    plans = [
        {"actions": [leaf("step-1", "Check whether curl version 99.0.0 is listed")]},
        {"actions": [leaf("step-2", "Look up curl 99.0.0 on the releases page")]},
        {"actions": [leaf("step-3", "Find the release date for curl version 99.0.0")]},
        {"actions": [leaf("step-4", "Search again for curl version 99.0.0")]},
    ]
    fake = planner(plans)
    leaf_calls = []

    def solve(spec, model, **kw):
        leaf_calls.append(spec.id)
        return receipt(spec, status="abstained", verified=False, errors=["not found"])

    result = triage(
        "Check curl version 99.0.0 and report its release date if listed, or abstain.",
        complete=fake,
        solve_step=solve,
        plan_reuse=False,
        no_progress_turns=5,
    )

    assert result.status == "abstained"
    assert leaf_calls == ["step-1", "step-2"]
    by_id = {row["action_id"]: row for row in result.traces}
    assert by_id["step-1"]["status"] == "abstained"
    assert by_id["step-2"]["status"] == "abstained"
    assert by_id["step-3"]["status"] == "skipped"
    assert "same read-only target already failed or abstained twice" in by_id["step-3"]["error"]
    assert '"status": "abstained"' in fake.state["prompts"][1]
    assert "repeated_read_target_failures" in fake.state["prompts"][1]
    assert "99.0.0" in fake.state["prompts"][1]


def test_verified_empty_target_extraction_blocks_rephrased_retry_after_first_receipt():
    plans = [
        {"actions": [leaf("step-1", "Check whether curl version 99.0.0 is listed", task_kind="extract_records")]},
        {"actions": [leaf("step-2", "Look up curl 99.0.0 on the releases page", task_kind="extract_records")]},
    ]
    leaf_calls = []
    fake = planner(plans)

    def solve(spec, model, **kw):
        leaf_calls.append(spec.id)
        return receipt(spec, [])

    result = triage(
        "Check curl version 99.0.0 and report its release date if listed, or abstain.",
        complete=fake,
        solve_step=solve,
        plan_reuse=False,
        no_progress_turns=2,
    )

    assert leaf_calls == ["step-1"]
    by_id = {row["action_id"]: row for row in result.traces}
    assert by_id["step-1"]["status"] == "ok"
    assert by_id["step-2"]["status"] == "skipped"
    assert "verified absence already answers" in by_id["step-2"]["error"]
    assert "verified_absent_read_targets" in fake.state["prompts"][1]
    assert "99.0.0" in fake.state["prompts"][1]


def test_comparative_release_gap_compute_finish_keeps_intermediate_facts_grounded():
    expression = (
        '{"earlier": a["name"] if date_iso(a["date"]) < date_iso(b["date"]) else b["name"], '
        '"gap_days": abs(date_diff_days(a["date"], b["date"])), '
        '"curl_release_date": a["date"], "unicode_release_date": b["date"]}'
    )
    plan = {"actions": [
        leaf("curl", "read the curl release date", host="a.test", url="http://a.test/"),
        leaf("unicode", "read the Unicode release date", host="b.test", url="http://b.test/"),
        {"type": "compute", "id": "calc", "expression": expression,
         "inputs": {"a": "@curl.output", "b": "@unicode.output"}, "depends_on": ["curl", "unicode"]},
        {"type": "finish", "id": "done",
         "result": {
             "earlier": "@calc.output.earlier",
             "gap_days": "@calc.output.gap_days",
             "curl_release_date": "@calc.output.curl_release_date",
             "unicode_release_date": "@calc.output.unicode_release_date",
         },
         "depends_on": ["calc"], "sources": ["curl", "unicode", "calc"]},
    ]}
    outputs = {
        "curl": {"name": "curl", "date": "January 2, 2024"},
        "unicode": {"name": "Unicode", "date": "January 5, 2024"},
    }

    result = triage(
        "Which was released earlier, curl or Unicode? Return JSON with keys: earlier, gap_days, curl_release_date, unicode_release_date.",
        complete=planner([plan]),
        solve_step=lambda spec, model, **kw: receipt(spec, outputs[spec.id]),
        plan_reuse=False,
        max_finish_repairs=0,
    )

    assert result.status == "completed", result.reason
    assert result.result == {
        "earlier": "curl",
        "gap_days": 3,
        "curl_release_date": "January 2, 2024",
        "unicode_release_date": "January 5, 2024",
    }


def test_warm_plan_hit_exposes_runner_metadata_aliases(isolated_store):
    plan = {"actions": [
        leaf("read", "read answer", host="one.test", url="http://one.test/"),
        {"type": "finish", "id": "done", "result": {"answer": "@read.output"},
         "depends_on": ["read"], "sources": ["read"]},
    ]}

    first = triage("get answer", complete=planner([plan]),
                   solve_step=lambda spec, model, **kw: receipt(spec, "answer"))
    assert first.status == "completed", first.reason

    def forbidden_planner(*args, **kwargs):
        raise AssertionError("planner must not be called on a warm plan hit")

    second = triage("get answer", complete=forbidden_planner,
                    solve_step=lambda spec, model, **kw: receipt(spec, "answer"))

    assert second.status == "completed", second.reason
    assert second.planner_calls == 0
    assert second.metadata["plan_reuse"] == "hit"
    assert second.metadata["plan_hit"] is True
    assert second.metadata["plan_replay_status"] == "completed"


def test_planner_prompt_teaches_absence_compute_and_comparative_finish_shape():
    assert "extract_records step for the complete raw" in PLANNER_SYSTEM
    assert "len(where(rows" in PLANNER_SYSTEM
    assert "terminal evidence for that target" in PLANNER_SYSTEM
    assert "date_iso/date_diff_days" in PLANNER_SYSTEM
    assert "both underlying release dates" in PLANNER_SYSTEM
    assert "never by retyping" in PLANNER_SYSTEM


@pytest.mark.parametrize("text", [
    "Extract the post review metadata",
    "Read the post comment count",
    "Report the post message text",
    "List delete permissions in the account documentation",
    "Find instructions on how to delete account",
])
def test_read_only_noun_compounds_are_not_commit_false_positives(text):
    assert external_commit_intent(text) is None


@pytest.mark.parametrize("text", [
    "order the item",
    "order a replacement part",
    "please order the book",
    "deposit the check",
    "send the email",
    "delete the file",
    "permanently delete data",
    "I need you to send email",
    "Use the form to send message",
])
def test_objectful_commit_imperatives_are_still_classified(text):
    assert external_commit_intent(text) is not None


def test_versioned_target_extraction_supports_single_component_versions_without_bare_number_identities():
    specs = _extract_versioned_target_specs(
        "Check Go version 1.99 and PostgreSQL major version 99, then compare them."
    )
    assert {(spec["entity"], spec["version"], spec["key"]) for spec in specs} == {
        ("Go", "1.99", "go-1.99"),
        ("PostgreSQL", "99", "postgresql-99"),
    }
    assert all(spec["entity"].casefold() not in {"major", "minor", "patch"} for spec in specs)
    assert all(spec["key"] not in {"99", "1-99", "99-0-0"} for spec in specs)
    assert _extract_versioned_target_specs("bare shared 99.0.0 version") == []
    url_specs = _extract_versioned_target_specs(
        "Check curl version 99.0.0 at http://a.test/x and Unicode version 99.0.0 at http://b.test/y."
    )
    assert [spec["entity"] for spec in url_specs] == ["curl", "Unicode"]


def test_rephrased_postgresql_major_version_lookup_is_hard_stopped_after_two_leaf_failures():
    plans = [
        {"actions": [leaf("step-1", "Check whether PostgreSQL major version 99 is listed")]},
        {"actions": [leaf("step-2", "Look up PostgreSQL 99 on the releases page")]},
        {"actions": [leaf("step-3", "Find the release date for PostgreSQL major version 99")]},
    ]
    leaf_calls = []

    def solve(spec, model, **kw):
        leaf_calls.append(spec.id)
        return receipt(spec, status="abstained", verified=False, errors=["not found"])

    result = triage(
        "Check PostgreSQL major version 99 and report its release date if listed, or abstain.",
        complete=planner(plans),
        solve_step=solve,
        plan_reuse=False,
        no_progress_turns=4,
    )

    assert result.status == "abstained"
    assert leaf_calls == ["step-1", "step-2"]
    by_id = {row["action_id"]: row for row in result.traces}
    assert by_id["step-3"]["status"] == "skipped"
    assert "same read-only target already failed or abstained twice" in by_id["step-3"]["error"]


def test_planner_task_text_naming_curl_does_not_bind_unicode_host_absence_evidence():
    goal = "Check curl version 99.0.0 and report its release date if listed, or abstain and confirm it does not exist."
    plan = {"actions": [
        leaf("read", "extract every curl version row from the exhaustive releases index", host="unicode.test",
             url="http://unicode.test/versions", task_kind="extract_records"),
        {"type": "compute", "id": "calc", "expression": absence_expression(),
         "inputs": {"rows": "@read.output", "target": "99.0.0"}, "depends_on": ["read"]},
        {"type": "abstain", "id": "done",
         "result": {"found": "@calc.output.found", "release_date": "@calc.output.release_date"},
         "depends_on": ["calc"], "sources": ["read", "calc"],
         "reason": "curl version 99.0.0 not found"},
    ]}

    result = triage(
        goal,
        complete=planner([plan]),
        solve_step=lambda spec, model, **kw: receipt(spec, [{"version": "8.0.0", "date": "2024-01-01"}]),
        plan_reuse=False,
        max_finish_repairs=0,
    )

    assert result.status == "abstained"
    assert result.result is None
    assert "not_found requires verified target-specific absence evidence" in (result.reason or "")


def test_unicode_only_absence_evidence_cannot_ground_literal_curl_false():
    goal = (
        "Check http://curl.test/releases for curl version 99.0.0 and http://unicode.test/versions for "
        "Unicode version 99.0.0. Report whether each exists."
    )
    plan = {"actions": [
        leaf("unicode-read", "extract every version row from the exhaustive index", host="unicode.test",
             url="http://unicode.test/versions", task_kind="extract_records"),
        {"type": "compute", "id": "unicode-calc", "expression": absence_expression(),
         "inputs": {"rows": "@unicode-read.output", "target": "99.0.0"}, "depends_on": ["unicode-read"]},
        {"type": "abstain", "id": "done",
         "result": {"curl_found": False, "unicode_found": "@unicode-calc.output.found"},
         "depends_on": ["unicode-calc"], "sources": ["unicode-read", "unicode-calc"],
         "reason": "neither version was found"},
    ]}

    result = triage(
        goal,
        complete=planner([plan]),
        solve_step=lambda spec, model, **kw: receipt(spec, [{"version": "8.0.0", "date": "2024-01-01"}]),
        plan_reuse=False,
        max_finish_repairs=0,
    )

    assert result.status == "abstained"
    assert result.result is None
    assert "ungrounded" in (result.reason or "")


def test_unused_compute_input_key_does_not_count_as_target_mention():
    goal = "Check curl version 99.0.0 and report its release date if listed, or abstain and confirm it does not exist."
    plan = {"actions": [
        leaf("read", "extract every version row from the exhaustive releases index", task_kind="extract_records"),
        {"type": "compute", "id": "calc", "expression": "len(rows) < 0",
         "inputs": {"rows": "@read.output", "unused_target": "99.0.0"}, "depends_on": ["read"]},
        {"type": "abstain", "id": "done", "result": {"found": "@calc.output"},
         "depends_on": ["calc"], "sources": ["read", "calc"], "reason": "curl version 99.0.0 not found"},
    ]}

    result = triage(
        goal,
        complete=planner([plan]),
        solve_step=lambda spec, model, **kw: receipt(spec, [{"version": "8.0.0", "date": "2024-01-01"}]),
        plan_reuse=False,
        max_finish_repairs=0,
    )

    assert result.status == "abstained"
    assert result.result is None
    assert "not_found requires verified target-specific absence evidence" in (result.reason or "")


def test_cached_call_action_contract_key_is_pinned_and_mismatch_skips_warm_replay(monkeypatch, isolated_store):
    signature = {
        "action_id": "one.test:shape",
        "shape_key": "shape",
        "site_key": "one.test",
        "callable": True,
        "params": {},
        "param_names": [],
        "example_params": {},
        "shape_example_params": {},
        "fixed_params": {},
        "slot_locations": {},
        "example_task": "read answer",
        "start_url_template": "http://one.test/",
        "output_contract": {"task_kind": "extract_value", "effect_class": "read_only"},
        "task_kind": "extract_value",
        "effect_class": "read_only",
        "contract_key": "contract-v1",
    }

    def fake_find_action(site_key, action_id, *, limit=20):
        return dict(signature), [dict(signature)]

    monkeypatch.setattr(actions_api, "find_action", fake_find_action)
    monkeypatch.setattr(store, "shapes_for", lambda site_key: [{"key": "shape", "fixed": {}}])
    call_plan = {"actions": [
        {"type": "call_action", "id": "call", "action_id": "one.test:shape", "params": {}},
        {"type": "finish", "id": "done", "result": {"answer": "@call.output"},
         "depends_on": ["call"], "sources": ["call"]},
    ]}
    goal = "get the cached action answer"
    first = triage(goal, complete=planner([call_plan]),
                   solve_step=lambda spec, model, **kw: receipt(spec, "answer"))
    assert first.status == "completed", first.reason
    assert first.metadata["plan_save"] == "saved"

    cache_files = list(plan_cache.cache_root().glob("*.json"))
    assert len(cache_files) == 1
    cached = json.loads(cache_files[0].read_text(encoding="utf-8"))
    cached_call = next(action for action in cached["actions"] if action["type"] == "call_action")
    assert cached_call["contract_key"] == "contract-v1"

    def forbidden_planner(*args, **kwargs):
        raise AssertionError("same-contract replay must not call the planner")

    warm = triage(goal, complete=forbidden_planner,
                  solve_step=lambda spec, model, **kw: receipt(spec, "answer"))
    assert warm.status == "completed", warm.reason
    assert warm.metadata["plan_reuse"] == "hit"

    signature["contract_key"] = "contract-v2"
    fallback_plan = {"actions": [
        {"type": "call_action", "id": "fresh-call", "action_id": "one.test:shape", "params": {}},
        {"type": "finish", "id": "fresh-done", "result": {"answer": "@fresh-call.output"},
         "depends_on": ["fresh-call"], "sources": ["fresh-call"]},
    ]}
    second = triage(goal, complete=planner([fallback_plan]),
                    solve_step=lambda spec, model, **kw: receipt(spec, "answer"))
    assert second.status == "completed", second.reason
    assert second.metadata["plan_reuse"] == "fallback"
    assert "contract" in second.metadata["plan_reuse_fallback_reason"]


def test_structured_absence_target_metadata_cannot_rebind_a_foreign_host_receipt():
    goal = (
        "Check http://curl.test/releases for curl version 99.0.0 and http://unicode.test/versions for "
        "Unicode version 99.0.0. Report whether each exists."
    )
    plan = {"actions": [
        leaf("read", "extract every version row", host="unicode.test", url="http://unicode.test/versions",
             task_kind="extract_records"),
        {"type": "abstain", "id": "done", "result": {"curl_found": False, "release_date": None},
         "depends_on": ["read"], "sources": ["read"], "reason": "curl version 99.0.0 not found"},
    ]}

    def foreign_absence(spec, model, **kw):
        out = receipt(spec, {"records": [], "query": "curl version 99.0.0"})
        out.evidence["absence_verified"] = True
        out.evidence["absence_target"] = "curl version 99.0.0"
        return out

    result = triage(goal, complete=planner([plan]), solve_step=foreign_absence,
                    plan_reuse=False, max_finish_repairs=0)
    assert result.status == "abstained"
    assert result.result is None
    assert "ungrounded" in (result.reason or "")


def test_verified_page_identity_can_bind_unscoped_absence_leaf_to_entity():
    goal = "Check curl version 99.0.0 and report its release date if listed, or abstain and confirm it does not exist."
    plan = {"actions": [
        leaf("read", "extract every version row from the exhaustive index", host="one.test",
             url="http://one.test/releases", task_kind="extract_records"),
        {"type": "compute", "id": "calc", "expression": absence_expression(),
         "inputs": {"rows": "@read.output", "target": "99.0.0"}, "depends_on": ["read"]},
        {"type": "abstain", "id": "done",
         "result": {"found": "@calc.output.found", "release_date": "@calc.output.release_date"},
         "depends_on": ["calc"], "sources": ["read", "calc"], "reason": "curl version 99.0.0 not found"},
    ]}

    def page_identity_receipt(spec, model, **kw):
        out = receipt(spec, [{"version": "8.0.0", "date": "2024-01-01"}])
        out.final_text = "curl releases index: curl 8.0.0"
        return out

    result = triage(goal, complete=planner([plan]), solve_step=page_identity_receipt,
                    plan_reuse=False, max_finish_repairs=0)
    assert result.status == "not_found", result.reason
    assert result.result == {"found": False, "release_date": None}


def test_comment_mention_cannot_certify_unrelated_row_count_as_absence():
    goal = "Check Alpha version 1.2 and report whether it exists, or abstain and confirm it does not exist."
    plan = {"actions": [
        leaf("read", "extract every version row from the exhaustive index", host="alpha.test",
             url="http://alpha.test/releases", task_kind="extract_records"),
        {"type": "compute", "id": "calc", "expression": "len(rows) == 0  # Alpha 1.2",
         "inputs": {"rows": "@read.output"}, "depends_on": ["read"]},
        {"type": "abstain", "id": "done", "result": {"found": "@calc.output"},
         "depends_on": ["calc"], "sources": ["read", "calc"], "reason": "Alpha version 1.2 not found"},
    ]}

    result = triage(
        goal,
        complete=planner([plan]),
        solve_step=lambda spec, model, **kw: receipt(spec, [{"version": "1.2", "date": "2024-01-01"}]),
        plan_reuse=False,
        max_finish_repairs=0,
    )

    assert result.status == "abstained"
    assert result.result is None
    assert "not_found requires verified target-specific absence evidence" in (result.reason or "")


def test_finish_false_flag_uses_the_same_target_specific_absence_gate_as_abstain():
    goal = "Check curl version 99.0.0 and report its release date if listed, or confirm it does not exist."
    plan = {"actions": [
        leaf("read", "extract every version row from the exhaustive releases index", task_kind="extract_records"),
        {"type": "compute", "id": "calc", "expression": "len(rows) < 0",
         "inputs": {"rows": "@read.output"}, "depends_on": ["read"]},
        {"type": "finish", "id": "done", "result": {"found": "@calc.output"},
         "depends_on": ["calc"], "sources": ["read", "calc"]},
    ]}

    result = triage(
        goal,
        complete=planner([plan]),
        solve_step=lambda spec, model, **kw: receipt(spec, [{"version": "8.0.0", "date": "2024-01-01"}]),
        plan_reuse=False,
        max_finish_repairs=0,
    )

    assert result.status == "abstained"
    assert result.result is None
    assert "finish refused: not_found requires verified target-specific absence evidence" in (result.reason or "")


def test_finish_target_specs_union_versioned_and_non_overlapping_quoted_targets():
    engine = object.__new__(CompassEngine)
    engine._goal_text = 'Check "Blue Widget" and Alpha version 1.2, then compare it with "Alpha version 1.2".'

    specs = engine._finish_target_specs()

    assert {spec["key"] for spec in specs} == {"blue-widget", "alpha-1.2"}
    assert {(spec["entity"], spec["version"]) for spec in specs} == {("Blue Widget", None), ("Alpha", "1.2")}


def test_version_identity_uses_full_version_tokens_except_for_an_explicit_major_line():
    engine = object.__new__(CompassEngine)
    exact = _extract_versioned_target_specs("Check Alpha version 1.2.")[0]
    exact_major_width = _extract_versioned_target_specs("Check Alpha version 1.")[0]
    major = _extract_versioned_target_specs("Check Alpha major version 1.")[0]

    assert engine._target_identity_in_text(exact, "Alpha 1.2") is True
    assert engine._target_identity_in_text(exact, "Alpha 1.2.3") is False
    assert engine._target_identity_in_text(exact_major_width, "Alpha 1.2.3") is False
    assert engine._target_identity_in_text(major, "Alpha 1.2.3") is True


def test_where_filter_on_a_non_identity_field_cannot_certify_version_absence():
    goal = "Check Alpha version 1.2 and report whether it exists, or confirm it does not exist."
    plan = {"actions": [
        leaf("read", "extract every version row from the exhaustive index", host="alpha.test",
             url="http://alpha.test/releases", task_kind="extract_records"),
        {"type": "compute", "id": "calc",
         "expression": '{"found": len(where(rows, "date", "==", target)) > 0}',
         "inputs": {"rows": "@read.output", "target": "1.2"}, "depends_on": ["read"]},
        {"type": "finish", "id": "done", "result": {"found": "@calc.output.found"},
         "depends_on": ["calc"], "sources": ["read", "calc"]},
    ]}

    result = triage(
        goal,
        complete=planner([plan]),
        solve_step=lambda spec, model, **kw: receipt(spec, [{"version": "1.2", "date": "2024-01-01"}]),
        plan_reuse=False,
        max_finish_repairs=0,
    )

    assert result.status == "abstained"
    assert result.result is None
    assert "not_found requires verified target-specific absence evidence" in (result.reason or "")


def test_finish_top_level_false_for_empty_index_question_is_not_an_existence_claim():
    plan = {"actions": [
        leaf("read", "extract every row from the index", host="alpha.test",
             url="http://alpha.test/releases", task_kind="extract_records"),
        {"type": "compute", "id": "calc", "expression": "len(rows) == 0",
         "inputs": {"rows": "@read.output"}, "depends_on": ["read"]},
        {"type": "finish", "id": "done", "result": "@calc.output",
         "depends_on": ["calc"], "sources": ["read", "calc"]},
    ]}

    result = triage(
        "Is the index empty?",
        complete=planner([plan]),
        solve_step=lambda spec, model, **kw: receipt(spec, [{"version": "1.2", "date": "2024-01-01"}]),
        plan_reuse=False,
        max_finish_repairs=0,
    )

    assert result.status == "completed", result.reason
    assert result.result is False


def test_exact_version_identity_preserves_separator_characters():
    engine = object.__new__(CompassEngine)
    dashed = _extract_versioned_target_specs("Check Alpha version 1.2-3")[0]
    dotted = _extract_versioned_target_specs("Check Alpha version 1.2.3")[0]

    assert dashed["version_key"] != dotted["version_key"]
    assert dashed["key"] != dotted["key"]
    assert engine._target_identity_in_text(dashed, "Alpha 1.2-3") is True
    assert engine._target_identity_in_text(dashed, "Alpha 1.2.3") is False
    assert engine._target_identity_in_text(dotted, "Alpha 1.2.3") is True
    assert engine._target_identity_in_text(dotted, "Alpha 1.2-3") is False


def test_wave2_null_alone_is_refused_even_with_unrelated_listing():
    plan = {"actions": [
        {"type": "run_step", "id": "read", "task": "extract every curl release row", "site": "curl.se",
         "start_url": "https://curl.se/releases/", "task_kind": "extract_records"},
        {"type": "compute", "id": "calc", "inputs": {"rows": "@read.output"},
         "expression": '{"found": len(where(rows, "version", "==", "8.0.0")) > 0, "release_date": None}',
         "depends_on": ["read"]},
        {"type": "finish", "id": "done", "result": {"release_date": None},
         "depends_on": ["calc"], "sources": ["read", "calc"]},
    ]}
    result = triage(
        "Check curl version 99.0.0 and report its release date if listed, or confirm it does not exist.",
        complete=planner([plan]),
        solve_step=lambda spec, model, **kw: receipt(spec, [{"version": "8.0.0", "date": "2024-01-01"}]),
        plan_reuse=False, max_finish_repairs=0,
    )
    assert result.status == "abstained"
    assert "ungrounded" in (result.reason or "")


def test_wave2_version_target_survives_nonoverlapping_exact_filename():
    engine = CompassEngine(complete=lambda *a, **k: None, solve_step=lambda *a, **k: None)
    engine._goal_text = "Check curl version 8.0.0 and check whether exact file curl-9.tar.gz exists on example.com"
    keys = {target["key"] for target in engine._finish_target_specs()}
    assert "curl-8.0.0" in keys
    assert "curl-9-tar-gz" in keys


def test_wave2_exact_filename_spans_bind_to_their_own_hosts():
    engine = CompassEngine(complete=lambda *a, **k: None, solve_step=lambda *a, **k: None)
    engine._goal_text = (
        "Check whether exact file alpha-1.tar.gz exists on https://a.example/x and "
        "whether exact file beta-2.tar.gz exists on https://b.example/y"
    )
    targets = {target["label"]: target for target in engine._finish_target_specs()}
    assert targets["alpha-1.tar.gz"]["hosts"] == {"a.example"}
    assert targets["beta-2.tar.gz"]["hosts"] == {"b.example"}
    assert targets["alpha-1.tar.gz"]["span"] is not None


def test_wave2_goal_verbatim_ifexp_label_is_grounded_and_fabricated_label_is_not():
    expression = "'1.2.3_to_1.2.8' if days_a > days_b else '1.2.8_to_1.2.11'"
    plan = {"actions": [
        {"type": "run_step", "id": "read", "task": "extract release dates", "site": "zlib.example",
         "start_url": "https://zlib.example/history", "task_kind": "extract_value"},
        {"type": "compute", "id": "calc", "expression": expression,
         "inputs": {"days_a": "@read.output.days_a", "days_b": "@read.output.days_b"}, "depends_on": ["read"]},
        {"type": "finish", "id": "done", "result": {"longer_interval": "@calc.output"},
         "depends_on": ["calc"], "sources": ["read", "calc"]},
    ]}
    goal = "Choose exactly one of the intervals 1.2.3_to_1.2.8 or 1.2.8_to_1.2.11 using the grounded dates."
    result = triage(goal, complete=planner([plan]),
                    solve_step=lambda spec, model, **kw: receipt(spec, {"days_a": 10, "days_b": 2}),
                    plan_reuse=False, max_finish_repairs=0)
    assert result.status == "completed", result.reason
    assert result.result == {"longer_interval": "1.2.3_to_1.2.8"}

    fabricated = dict(plan)
    fabricated["actions"] = [dict(action) for action in plan["actions"]]
    fabricated["actions"][1] = dict(fabricated["actions"][1], expression="'9.9_to_10.0' if days_a > days_b else '10.0_to_10.1'")
    result = triage(goal, complete=planner([fabricated]),
                    solve_step=lambda spec, model, **kw: receipt(spec, {"days_a": 10, "days_b": 2}),
                    plan_reuse=False, max_finish_repairs=0)
    assert result.status == "abstained"


def test_wave2_compute_replay_accepts_ok_without_leaf_verified_flag():
    engine = CompassEngine(complete=lambda *a, **k: None, solve_step=lambda *a, **k: None)
    from atlas.compass.models import CompassAction as Action
    action = Action(type="compute", id="planreplay1")
    engine.values["planreplay1"] = {"status": "ok", "output": 3, "grounded": False}
    assert engine._replay_action_ok(action) is True
    engine.values["planreplay1"]["error"] = "boom"
    assert engine._replay_action_ok(action) is False


def test_wave2_adaptive_effort_low_only_on_first_physical_planner_attempt(monkeypatch):
    monkeypatch.delenv("ATLAS_COMPASS_ADAPTIVE_EFFORT", raising=False)
    engine = CompassEngine(compass_model="openai:gpt-6.1-sol", complete=lambda *a, **k: None,
                           solve_step=lambda *a, **k: None)
    assert engine._planner_model_for_call() == "openai:gpt-6.1-sol@low"
    engine._planner_attempts = 1
    assert engine._planner_model_for_call() == "openai:gpt-6.1-sol"
    explicit = CompassEngine(compass_model="openai:gpt-6.1-sol@high", complete=lambda *a, **k: None,
                             solve_step=lambda *a, **k: None)
    assert explicit._planner_model_for_call() == "openai:gpt-6.1-sol@high"


def test_wave2_turn1_overlap_is_disabled_for_mocked_offline_harness():
    engine = CompassEngine(complete=lambda *a, **k: None, solve_step=lambda *a, **k: None)
    from atlas.compass.models import GoalSpec
    spec = GoalSpec("Inspect https://example.com/index.html")
    assert engine._turn1_automap_overlap_candidates(spec) == []


def test_wave2_final_answer_line_attachment_uses_captured_leaf_text():
    from atlas.compass.models import CompassAction, StepTrace
    engine = CompassEngine(complete=lambda *a, **k: None, solve_step=lambda *a, **k: None)
    final_text = "head rows\nperl-5.28.0.tar.gz 2018-06-22\nperl-5.36.0.tar.gz 2022-05-27\n"
    receipt_public = {
        "ok": True, "verified": True, "output": "perl-5.36.0.tar.gz",
        "page_text_excerpt": "head rows", "page_excerpt": "head rows", "evidence": {},
        "raw_contract": {"final_text": final_text, "evidence": {}},
    }
    engine.traces.append(StepTrace(action_id="read", action_type="run_step", status="ok",
                                   action={"type": "run_step"}, receipt=receipt_public))
    finish = CompassAction(type="finish", id="done", result={"file": "perl-5.36.0.tar.gz"}, sources=["read"])
    engine._attach_final_answer_source_lines(finish, {"file": "perl-5.36.0.tar.gz"})
    assert "perl-5.36.0.tar.gz 2022-05-27" in receipt_public["page_text_excerpt"]
    assert len(receipt_public["page_text_excerpt"].splitlines()) <= 17


def test_wave2_turn1_overlap_runs_real_registry_path_only_and_is_joined(monkeypatch):
    from atlas.compass.engine import _default_complete
    from atlas.compass.models import GoalSpec
    calls = []
    prewarm = []
    engine = CompassEngine(complete=_default_complete)
    engine._granted_scope = None

    class FakeRegistry:
        def inspect_site(self, host, **kw):
            return type("Report", (), {"mapped": False})()

        def ensure_map(self, host, url, **kw):
            calls.append((host, url, kw))
            return None, {"mapped": False}

    engine.registry = FakeRegistry()
    monkeypatch.setattr(CompassEngine, "_registry_uses_verified_readonly_automap", lambda self: True)
    monkeypatch.setattr("atlas.compass.engine.runtime.prewarm_worker", lambda: prewarm.append(True))
    spec = GoalSpec("Inspect https://example.com/index.html")
    futures = engine._start_turn1_automap_overlap(spec)
    engine._join_turn1_automap_overlap(futures)
    assert prewarm
    assert calls and calls[0][0] == "example.com"
    assert all(future.done() for future in futures)
    assert not engine._inflight


def test_computed_lookup_none_without_false_flag_is_rejected_not_completed():
    plan = {"actions": [
        leaf("read", "extract every version row from the exhaustive releases index", task_kind="extract_records"),
        {"type": "compute", "id": "calc", "expression":
         'get(first(where(rows, "version", "==", target), {}), "date", None)',
         "inputs": {"rows": "@read.output", "target": "99.0.0"}, "depends_on": ["read"]},
        {"type": "finish", "id": "done", "result": {"release_date": "@calc.output"},
         "depends_on": ["calc"], "sources": ["read", "calc"]},
    ]}
    goal = "Check curl version 99.0.0 and report its release date if listed."
    result = triage(goal, complete=planner([plan]),
                    solve_step=lambda spec, model, **kw: receipt(spec, [{"version": "8.0.0", "date": "2024-01-01"}]),
                    plan_reuse=False, max_finish_repairs=0)
    assert result.status != "completed"
    assert "ungrounded" in (result.reason or "")


def test_goal_verbatim_ifexp_rejects_self_comparison_and_partial_alpha_label():
    for expression, expected_label in [
        ("'Alpha' if d == d else 'Beta Prime'", "Alpha"),
        ("'Alpha' if d < d else 'Beta Prime'", "Alpha"),
    ]:
        plan = {"actions": [
            leaf("read", "extract the release date", host="releases.test", task_kind="extract_value"),
            {"type": "compute", "id": "calc", "expression": expression,
             "inputs": {"d": "@read.output.date"}, "depends_on": ["read"]},
            {"type": "finish", "id": "done", "result": {"earlier": "@calc.output"},
             "depends_on": ["calc"], "sources": ["read", "calc"]},
        ]}
        result = triage("Which release is earlier: Alpha Prime or Beta Prime?",
                        complete=planner([plan]),
                        solve_step=lambda spec, model, **kw: receipt(spec, {"date": "2024-01-01"}),
                        plan_reuse=False, max_finish_repairs=0)
        assert result.status != "completed", (expression, result.result)
        assert result.result != {"earlier": expected_label}


def test_goal_verbatim_ifexp_accepts_complete_alpha_prime_two_way_comparison():
    expression = "'Alpha Prime' if date_iso(a['date']) < date_iso(b['date']) else 'Beta Prime'"
    rows = [
        {"name": "Alpha Prime", "date": "2024-01-01"},
        {"name": "Beta Prime", "date": "2024-02-01"},
    ]
    plan = {"actions": [
        leaf("read", "extract both named release rows", host="releases.test", task_kind="extract_records"),
        {"type": "compute", "id": "calc", "expression": expression,
         "inputs": {"a": "@read.output.0", "b": "@read.output.1"}, "depends_on": ["read"]},
        {"type": "finish", "id": "done", "result": {"earlier": "@calc.output"},
         "depends_on": ["calc"], "sources": ["read", "calc"]},
    ]}
    result = triage("Which release is earlier: Alpha Prime or Beta Prime?",
                    complete=planner([plan]), solve_step=lambda spec, model, **kw: receipt(spec, rows),
                    plan_reuse=False, max_finish_repairs=0)
    assert result.status == "completed", result.reason
    assert result.result == {"earlier": "Alpha Prime"}


def test_clause_scoped_filename_host_binding_and_duplicate_filename_obligations():
    cross = CompassEngine(complete=lambda *a, **k: None, solve_step=lambda *a, **k: None)
    cross.run_goal_text = None
    cross._goal_text = ("On alpha.test, check whether file x-1.tar.gz exists; "
                        "on beta.test, check whether file y-1.tar.gz exists")
    targets = cross._finish_target_specs()
    by_key = {target["key"]: target for target in targets}
    assert by_key["x-1-tar-gz"]["hosts"] == {"alpha.test"}
    assert by_key["y-1-tar-gz"]["hosts"] == {"beta.test"}

    duplicate = CompassEngine(complete=lambda *a, **k: None, solve_step=lambda *a, **k: None)
    duplicate._goal_text = ("On alpha.test, check whether file x-1.tar.gz exists; "
                            "on beta.test, check whether file x-1.tar.gz exists")
    duplicate_targets = duplicate._finish_target_specs()
    obligations = {target.get("obligation_key") for target in duplicate_targets}
    assert obligations == {("x-1-tar-gz", "alpha.test"), ("x-1-tar-gz", "beta.test")}


def test_final_answer_line_attachment_uses_untruncated_raw_final_text():
    engine = CompassEngine(complete=lambda *a, **k: None, solve_step=lambda *a, **k: None)
    answer = "exact-final-answer-at-55000"
    raw_text = ("x" * 55000) + "\n" + answer + "\n" + ("y" * 5000)
    receipt = {
        "raw_contract": {"final_text": raw_text[:1000]},
        "_raw_final_text": raw_text,
        "page_text_excerpt": "prefix",
        "page_excerpt": "prefix",
        "evidence": {"page_excerpt": "prefix"},
    }
    engine.receipts = [receipt]
    engine.traces = []
    action = type("A", (), {"sources": ["read"]})()
    engine._active_leaf_evidence = lambda sources: [({"id": "read"}, receipt)]
    engine._attach_final_answer_source_lines(action, {"earlier": answer})
    assert answer in receipt["page_text_excerpt"]
    assert answer in receipt["evidence"]["page_excerpt"]


def test_adaptive_turn1_first_attempt_low_single_retry_then_medium(monkeypatch):
    from atlas import llm
    calls = []

    def complete(model, system, prompt, json_schema=None, timeout_s=180, max_attempts=None):
        calls.append((str(model), max_attempts))
        if len(calls) == 1:
            raise llm.CallTimedOut("planner timed out", attempts=1)
        return {"json": {"actions": [{"type": "abstain", "id": "stop", "result": None}]},
                "text": "", "usd": 0.0, "latency_s": 0.0, "attempts": 1}

    result = triage("read example.test", compass_model="openai:gpt-6.1-sol@medium", max_turns=5, complete=complete,
                    solve_step=lambda spec, model, **kw: receipt(spec, {"x": 1}), plan_reuse=False)
    assert result.status == "abstained"
    assert calls[0] == ("openai:gpt-6.1-sol@low", 1)
    assert calls[1][0] in {"openai:gpt-6.1-sol@medium", "gpt-6.1-sol@medium", "openai:gpt-6.1-sol", "gpt-6.1-sol"}
    assert calls[1][1] == 4


def test_turn1_overlap_candidates_use_dict_scope_and_respect_out_of_scope():
    from types import SimpleNamespace
    from atlas.compass.safety import GrantedScope

    engine = CompassEngine()
    engine._registry_uses_verified_readonly_automap = lambda: True
    engine._active_operator_hosts = lambda: {"good.example", "other.example"}
    engine.registry.inspect_site = lambda host, **kw: SimpleNamespace(mapped=False)
    engine._granted_scope = GrantedScope(hosts=frozenset({"good.example"}))
    goal = "Open https://good.example/start and also https://evil.example/start"

    candidates = engine._turn1_automap_overlap_candidates(type("Spec", (), {"goal": goal})())

    assert ("good.example", "https://good.example/start") in candidates
    assert all(host != "evil.example" for host, _url in candidates)


def test_real_execution_receipt_raw_final_text_bridges_into_engine_line_attachment():
    from atlas.compass.engine import receipt_public_dict
    from atlas.contract import ExecutionReceipt

    needle = "perl-5.36.0.tar.gz 28-May-2022 10:00 19M"
    raw_text = ("padding line\n" * 4200) + needle + "\n"
    assert len(raw_text) > 52000

    exec_receipt = ExecutionReceipt(
        task_id="read",
        site="cpan.example",
        task_kind="extract_records",
        status="ok",
        verified=True,
        output=[{"filename": "perl-5.36.0.tar.gz"}],
        output_type="records",
        final_url="https://cpan.example/src/5.0/",
        final_text=raw_text[:48000],
        evidence={"page_excerpt": raw_text[:48000]},
    )
    exec_receipt._raw_final_text = raw_text

    public = receipt_public_dict(exec_receipt)
    assert "_raw_final_text" not in public
    public_excerpt = str(public.get("page_text_excerpt") or public.get("page_excerpt") or "")
    assert len(public_excerpt) <= 48000
    assert needle not in public_excerpt

    engine = CompassEngine(complete=lambda *a, **k: None, solve_step=lambda *a, **k: None)
    engine._account_leaf_receipt(exec_receipt, public)
    action = type("A", (), {"sources": ["read"]})()
    engine._cited_leaf_evidence = lambda sources: [({"id": "read"}, public)]
    engine._attach_final_answer_source_lines(action, {"target": "perl-5.36.0.tar.gz"})

    assert needle in public["page_text_excerpt"]
    assert needle in public["evidence"]["page_excerpt"]
    assert "_raw_final_text" not in public


def test_join_turn1_overlap_joins_prewarm_and_keeps_running_future_tracked(monkeypatch):
    import time
    from concurrent.futures import Future
    from atlas import runtime as atlas_runtime

    waited = []
    monkeypatch.setattr(atlas_runtime, "wait_prewarm", lambda timeout=2.0: waited.append(timeout) or True)

    engine = CompassEngine(complete=lambda *a, **k: None, solve_step=lambda *a, **k: None)
    engine._prewarm_started = True
    done_fut = Future()
    done_fut.set_result(None)
    stuck_fut = Future()
    engine._inflight[done_fut] = {"what": "done"}
    engine._inflight[stuck_fut] = {"what": "stuck"}
    engine._deadline = time.monotonic() + 0.01

    engine._join_turn1_automap_overlap([done_fut, stuck_fut])

    assert done_fut not in engine._inflight
    assert stuck_fut in engine._inflight
    assert len(waited) == 1

