"""Offline coverage for bounded compute helpers, diagnostics, interfaces and structured absence."""

import ast

import pytest

from atlas import store
from atlas.contract import ExecutionReceipt, output_contract_key
from atlas.compass import actions_api, triage
from atlas.compass.compute import ComputeError, evaluate
from atlas.compass.diagnostics import diagnose_action_failure
from atlas.compass import engine as compass_engine
from atlas.compass.engine import CompassEngine, _OriginEvaluator, _ProvenanceEvaluator
from atlas.compass.models import GoalSpec


@pytest.fixture
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setenv("ATLAS_PLAN_CACHE_DIR", str(tmp_path / "plans"))
    return tmp_path


def receipt(spec, output=None, *, evidence=None, status="ok", verified=True):
    ok = status == "ok" and verified
    return ExecutionReceipt(
        task_id=spec.id,
        site=spec.site or "",
        task_kind=spec.task_kind,
        effect_class=spec.effect_class,
        status=status,
        verified=verified,
        output=output if ok else None,
        output_type="dict" if isinstance(output, dict) else ("str" if isinstance(output, str) else "none"),
        final_url=spec.start_url,
        final_text=str(output or ""),
        session_id=spec.session_id,
        script_actions=[],
        evidence=dict(evidence or {}),
        errors=[] if ok else ["leaf abstained"],
    )


def external_receipt(spec, cause="bot_challenge: HTTP 403"):
    return ExecutionReceipt(
        task_id=spec.id,
        site=spec.site or "",
        task_kind=spec.task_kind,
        effect_class=spec.effect_class,
        status="external",
        verified=False,
        output=None,
        output_type="none",
        final_url=spec.start_url,
        final_text="",
        session_id=spec.session_id,
        script_actions=[],
        evidence={"external_status": 403},
        errors=[cause],
        external=cause,
    )


def sequence_planner(plans):
    state = {"index": 0}

    def complete(model, system, prompt, json_schema=None, timeout_s=180):
        plan = plans[min(state["index"], len(plans) - 1)]
        state["index"] += 1
        return {"json": plan, "text": "", "usd": 0.0, "latency_s": 0.0, "attempts": 1}
    return complete


def single_plan_complete(plan):
    def complete(model, system, prompt, json_schema=None, timeout_s=180):
        return {"json": plan, "text": "", "usd": 0.0, "latency_s": 0.0, "attempts": 1}
    return complete


# --------------------------------------------------------------------------- bounded compute helpers


def test_get_reads_existing_nested_paths_and_defaults_only_when_missing():
    row = {"price": 3, "none": None, "items": [{"name": "a"}, {"name": "b"}]}
    assert evaluate('get(row, "price", None)', {"row": row}) == 3
    assert evaluate('get(row, "none", "fallback")', {"row": row}) is None
    assert evaluate('get(row, "missing", "fallback")', {"row": row}) == "fallback"
    assert evaluate('get(row, "items.1.name")', {"row": row}) == "b"
    assert evaluate('get(row, "items.9.name", "fallback")', {"row": row}) == "fallback"
    assert evaluate('get(row, "items.-1.name")', {"row": row}) == "b"
    with pytest.raises(ComputeError):
        evaluate('get(row, "price.name", "fallback")', {"row": row})
    with pytest.raises(ComputeError):
        evaluate('get(row, "__class__", "fallback")', {"row": row})


def test_string_helpers_and_split_are_bounded():
    assert evaluate('lower(" AbC ")', {}) == " abc "
    assert evaluate('upper(" AbC ")', {}) == " ABC "
    assert evaluate('strip("  AbC\t")', {}) == "AbC"
    assert evaluate('split("a,b,,c", ",")', {}) == ["a", "b", "", "c"]
    assert evaluate('split("  a  b\tc  ")', {}) == ["a", "b", "c"]
    with pytest.raises(ComputeError):
        evaluate('split(text, ",")', {"text": "x," * 5000})
    with pytest.raises(ComputeError):
        evaluate('lower(1)', {})


def test_any_all_zip_enumerate_return_eager_json_values():
    assert evaluate('any([False, 0, "x"])', {}) is True
    assert evaluate('all([True, 1, "x"])', {}) is True
    assert evaluate('any([])', {}) is False
    assert evaluate('all([])', {}) is True
    zipped = evaluate('zip([1, 2, 3], ["a", "b"])', {})
    assert zipped == [[1, "a"], [2, "b"]]
    assert all(isinstance(row, list) for row in zipped)
    assert evaluate('zip(*lists)', {"lists": [[1, 2], ["a", "b"], [True, False]]}) == [[1, "a", True], [2, "b", False]]
    assert evaluate('enumerate(["a", "b"], start=4)', {}) == [[4, "a"], [5, "b"]]
    with pytest.raises(ComputeError):
        evaluate('zip(values)', {"values": [list(range(5001))]})
    with pytest.raises(ComputeError):
        evaluate('enumerate(values)', {"values": list(range(5001))})
    with pytest.raises(ComputeError):
        evaluate('enumerate(["a"], start=True)', {})


def test_zip_total_cell_budget_fails_closed_before_output_allocation():
    rows = [[0] * 200 for _ in range(200)]
    with pytest.raises(ComputeError, match="total cell"):
        evaluate('zip(*rows)', {"rows": rows})

    tree = ast.parse('zip(*rows)', mode="eval")
    provenance = _ProvenanceEvaluator({"rows": "G"}, {"rows": rows}).shape(tree)
    origin = _OriginEvaluator({"rows": frozenset({"read.output.rows"})}, {"rows": rows}).shape(tree)
    assert provenance == "U"
    assert origin is None


def test_date_helpers_parse_iso_rfc_and_english_dates():
    assert evaluate('date_iso("2024-01-02")', {}) == "2024-01-02"
    assert evaluate('date_iso("2024-01-02T03:04:05Z")', {}) == "2024-01-02"
    assert evaluate('date_iso("Tue, 02 Jan 2024 03:04:05 GMT")', {}) == "2024-01-02"
    assert evaluate('date_iso("January 2, 2024")', {}) == "2024-01-02"
    assert evaluate('date_iso("2 Jan 2024")', {}) == "2024-01-02"
    assert evaluate('date_diff_days("2024-01-03", "January 1, 2024")', {}) == 2
    assert evaluate('date_diff_days("2024-01-01", "2024-01-03")', {}) == -2
    with pytest.raises(ComputeError):
        evaluate('date_iso("not a date")', {})


@pytest.mark.parametrize(("text", "expected"), [
    ("2019-Mar-01 18:08", "2019-03-01"),
    ("2019-Mar-01 18:08:12 UTC", "2019-03-01"),
    ("2019-March-01", "2019-03-01"),
    ("31-May-2023 14:32", "2023-05-31"),
    ("14-Oct-2019 16:24", "2019-10-14"),
    ("9-Mar-2003", "2003-03-09"),
    ("19-Mar-98", "1998-03-19"),
    ("19-Mar-98 04:24:16 GMT", "1998-03-19"),
    ("2023-05-31 14:32", "2023-05-31"),
    ("2023-05-31 14:32:00", "2023-05-31"),
    ("2023-05-31 14:32:00 Z", "2023-05-31"),
    ("31 May 2023 14:32", "2023-05-31"),
    ("31 May 2023 14:32:05 UTC", "2023-05-31"),
    ("31-May-2023 14:32:05 +0000", "2023-05-31"),
    ("May 31 2023 14:32", "2023-05-31"),
    ("May 31 2023 14:32:05", "2023-05-31"),
    ("May 31, 2023", "2023-05-31"),
])
def test_date_iso_parses_web_directory_listing_datetimes(text, expected):
    assert evaluate(f"date_iso({text!r})", {}) == expected


def test_date_diff_days_accepts_web_directory_listing_datetimes():
    assert evaluate('date_diff_days("2023-05-31", "31-May-2023 14:32")', {}) == 0
    assert evaluate('date_diff_days("2019-03-02", "2019-Mar-01 18:08")', {}) == 1


@pytest.mark.parametrize("text", [
    "31-Feb-2023",
    "2019-Foo-01",
    "2023-05-31 25:99",
    "02/03/2023",
    "05/31/2023",
    "31/05/2023",
])
def test_web_datetime_parser_rejects_ambiguous_or_fabricated_dates(text):
    with pytest.raises(ComputeError):
        evaluate(f"date_iso({text!r})", {})


def test_base_aware_int_is_bounded():
    assert evaluate('int("ff", 16)', {}) == 255
    assert evaluate('int("101", 2)', {}) == 5
    assert evaluate('int("0xff", 16)', {}) == 255
    with pytest.raises(ComputeError):
        evaluate('int("f" * 1100, 16)', {})
    with pytest.raises(ComputeError):
        evaluate('int("9" * 1300, 10)', {})


# --------------------------------------------------------------------------- provenance synchronization


def _compute_run(expression, output=None):
    output = output or {
        "price": 5,
        "items": [1, 2],
        "text": " Hello,World ",
        "date": "2024-01-03",
        "flag": True,
        "hex": "ff",
    }
    plan = {"actions": [
        {"type": "run_step", "id": "read", "task": "read the prices", "site": "one.test",
         "start_url": "http://one.test/"},
        {"type": "compute", "id": "calc", "expression": expression,
         "inputs": {"row": "@read.output"}},
        {"type": "finish", "id": "done", "result": {"x": "@calc.output"}, "sources": ["calc"]},
    ]}
    return triage("prices", complete=single_plan_complete(plan),
                  solve_step=lambda s, m, **kw: receipt(s, output))


@pytest.mark.parametrize("expression, expected", [
    ('get(row, "price", None)', 5),
    ('get(row, "missing", row.price)', 5),
    ('get(row, "missing", None)', None),
    ('lower(row.text)', " hello,world "),
    ('strip(row.text)', "Hello,World"),
    ('replace(row.text, ",", "")', " HelloWorld "),
    ('row.text.replace(",", "")', " HelloWorld "),
    ('split(row.text, ",")[0]', " Hello"),
    ('date_diff_days(row.date, "2024-01-01")', 2),
    ('int(row.hex, 16)', 255),
    ('any([False, row.flag])', True),
    ('zip(row.items, [3, 4])[0][0]', 1),
    ('enumerate(row.items)[0][1]', 1),
    ('zip(*[row.items, row.items])[1][1]', 2),
])
def test_grounded_inputs_make_new_compute_helpers_finishable(expression, expected):
    result = _compute_run(expression)
    assert result.status == "completed", result.reason
    assert result.result == {"x": expected}


@pytest.mark.parametrize("expression", [
    'date_diff_days("2024-01-03", "2024-01-01")',
    'int("ff", 16)',
    'any([False, False])',
    'zip(row.items, [3, 4])[0][1]',
    'enumerate(row.items)[0][0]',
    'split("a,b", ",")[1]',
    'replace(row.text, "Hello", "Hi")',
    'row.text.replace("Hello", "Hi")',
])
def test_constants_or_missing_get_defaults_do_not_become_page_evidence(expression):
    result = _compute_run(expression)
    assert result.status == "abstained"
    assert "ungrounded" in (result.reason or "")


def _any_all_shapes(expression):
    inputs = {"gt": True, "gf": False}
    names = {"gt": "G", "gf": "G"}
    origins = {
        "gt": frozenset({"read.output.gt"}),
        "gf": frozenset({"read.output.gf"}),
    }
    tree = ast.parse(expression, mode="eval")
    return (
        _ProvenanceEvaluator(names, inputs).shape(tree),
        _OriginEvaluator(origins, inputs).shape(tree),
    )


@pytest.mark.parametrize("expression, grounded", [
    ('any([True, gf])', False),
    ('all([False, gt])', False),
    ('any([gt, False])', True),
    ('all([gf, True])', True),
    ('any([])', False),
    ('all([])', False),
    ('all([gt, True])', False),
    ('any([gf, False])', False),
])
def test_any_all_provenance_requires_a_decisive_grounded_witness(expression, grounded):
    provenance, origin = _any_all_shapes(expression)
    assert (provenance == "G") is grounded
    assert bool(origin) is grounded


def test_any_all_origin_positive_result_unions_grounded_witnesses_only():
    inputs = {"gt": True, "other_gt": True, "gf": False}
    origins = {
        "gt": frozenset({"read.output.gt"}),
        "other_gt": frozenset({"read.output.other_gt"}),
        "gf": frozenset({"read.output.gf"}),
    }
    tree = ast.parse('any([gt, other_gt, gf, False])', mode="eval")
    shape = _OriginEvaluator(origins, inputs).shape(tree)
    assert shape == frozenset({"read.output.gt", "read.output.other_gt"})

    tree = ast.parse('all([gf, gt, True])', mode="eval")
    shape = _OriginEvaluator(origins, inputs).shape(tree)
    assert shape == frozenset({"read.output.gf"})


def _absence_compute_run(expression, inputs, *, output=None):
    leaf_output = {"rows": [], "query": "Product A"} if output is None else output
    plan = {"actions": [
        {"type": "run_step", "id": "search", "task": "search for Product A", "site": "one.test",
         "start_url": "http://one.test/"},
        {"type": "compute", "id": "calc", "expression": expression, "inputs": inputs,
         "depends_on": ["search"]},
        {"type": "finish", "id": "done", "result": {"found": False, "file_name": "@calc.output"},
         "depends_on": ["calc"], "sources": ["search", "calc"]},
    ]}
    evidence = {"absence_verified": True, "absence_target": "Product A"}
    return triage(
        'Does "Product A" exist? Return JSON with keys: found (bool), file_name.',
        complete=single_plan_complete(plan),
        solve_step=lambda spec, model, **kw: receipt(spec, leaf_output, evidence=evidence),
        plan_reuse=False,
        max_finish_repairs=0,
    )


def test_conditional_absence_none_inherits_grounded_condition_and_finishes():
    result = _absence_compute_run(
        'matches[0]["file_name"] if len(matches) > 0 else None',
        {"matches": "@search.output.rows"},
    )
    assert result.status == "completed", result.reason
    assert result.result == {"found": False, "file_name": None}


def test_missing_get_none_inherits_grounded_container_and_finishes():
    result = _absence_compute_run(
        'get(row, "file_name", None)',
        {"row": "@search.output"},
    )
    assert result.status == "completed", result.reason
    assert result.result == {"found": False, "file_name": None}


def test_get_on_grounded_conditional_none_finishes():
    result = _absence_compute_run(
        'get(matches[0] if len(matches) > 0 else None, "file_name", None)',
        {"matches": "@search.output.rows"},
    )
    assert result.status == "completed", result.reason
    assert result.result == {"found": False, "file_name": None}


def test_get_on_grounded_none_from_prior_compute_finishes():
    plan = {"actions": [
        {"type": "run_step", "id": "search", "task": "search for Product A", "site": "one.test",
         "start_url": "http://one.test/"},
        {"type": "compute", "id": "pick", "expression": 'matches[0] if len(matches) > 0 else None',
         "inputs": {"matches": "@search.output.rows"}, "depends_on": ["search"]},
        {"type": "compute", "id": "detail", "expression": 'get(row, "file_name", None)',
         "inputs": {"row": "@pick.output"}, "depends_on": ["pick"]},
        {"type": "finish", "id": "done", "result": {"found": False, "file_name": "@detail.output"},
         "depends_on": ["detail"], "sources": ["search", "pick", "detail"]},
    ]}
    evidence = {"absence_verified": True, "absence_target": "Product A"}
    result = triage(
        'Does "Product A" exist? Return JSON with keys: found (bool), file_name.',
        complete=single_plan_complete(plan),
        solve_step=lambda spec, model, **kw: receipt(spec, {"rows": [], "query": "Product A"}, evidence=evidence),
        plan_reuse=False,
        max_finish_repairs=0,
    )
    assert result.status == "completed", result.reason
    assert result.result == {"found": False, "file_name": None}


@pytest.mark.parametrize("expression, inputs", [
    ('matches[0]["file_name"] if len(matches) > 0 else "invented"', {"matches": "@search.output.rows"}),
    ('get(row, "file_name", "invented")', {"row": "@search.output"}),
])
def test_non_none_literal_fallbacks_remain_ungrounded(expression, inputs):
    result = _absence_compute_run(expression, inputs)
    assert result.status == "abstained"
    assert "ungrounded" in (result.reason or "")


def test_bare_none_literal_in_finish_remains_ungrounded():
    plan = {"actions": [
        {"type": "run_step", "id": "search", "task": "list catalog products", "site": "one.test",
         "start_url": "http://one.test/"},
        {"type": "finish", "id": "done", "result": {"item": "@search.output[0].name", "file_name": None},
         "depends_on": ["search"], "sources": ["search"]},
    ]}
    result = triage(
        "List the catalog item and file_name.",
        complete=single_plan_complete(plan),
        solve_step=lambda spec, model, **kw: receipt(spec, [{"name": "Product B", "price": "10"}]),
        plan_reuse=False,
        max_finish_repairs=0,
    )
    assert result.status == "abstained"
    assert "ungrounded" in (result.reason or "")
    assert "$.file_name" in (result.reason or "")


def test_absence_none_origin_follows_grounded_condition_and_container():
    inputs = {"matches": [], "row": {}}
    names = {"matches": "G", "row": "G"}
    origins = {
        "matches": frozenset({"search.output.rows"}),
        "row": frozenset({"search.output"}),
    }
    conditional = ast.parse('matches[0]["file_name"] if len(matches) > 0 else None', mode="eval")
    missing_get = ast.parse('get(row, "file_name", None)', mode="eval")
    assert _ProvenanceEvaluator(names, inputs).shape(conditional) == "G"
    assert _OriginEvaluator(origins, inputs).shape(conditional) == frozenset({"search.output.rows"})
    assert _ProvenanceEvaluator(names, inputs).shape(missing_get) == "G"
    assert _OriginEvaluator(origins, inputs).shape(missing_get) == frozenset({"search.output"})

    constant_names = {"matches": "C", "row": "C"}
    constant_origins = {"matches": frozenset(), "row": frozenset()}
    assert _ProvenanceEvaluator(constant_names, inputs).shape(conditional) == "C"
    assert not _OriginEvaluator(constant_origins, inputs).shape(conditional)
    assert _ProvenanceEvaluator(constant_names, inputs).shape(missing_get) == "C"
    assert not _OriginEvaluator(constant_origins, inputs).shape(missing_get)

    false_fallback = ast.parse('matches[0]["file_name"] if len(matches) > 0 else False', mode="eval")
    invented_get = ast.parse('get(row, "file_name", "invented")', mode="eval")
    assert _ProvenanceEvaluator(names, inputs).shape(false_fallback) == "G"
    assert _ProvenanceEvaluator(names, inputs).shape(invented_get) == "C"


def test_engine_default_model_is_the_shared_compass_default():
    from atlas import compass_defaults

    assert compass_engine.DEFAULT_COMPASS_MODEL is compass_defaults.DEFAULT_COMPASS_MODEL


# --------------------------------------------------------------------------- diagnostics


def test_compute_failure_diagnosis_is_guided_and_raw_error_is_untrusted_only():
    raw = "ComputeError: untrusted boom marker; row.get is not allowed"
    diag = diagnose_action_failure("compute", raw, action_id="calc-1")
    assert diag.failure_class == "compute_expression"
    assert diag.recoverable is True
    assert diag.auto_retry_readonly is False
    assert "get(row, \"price\", None)" in diag.repair_hint
    assert "fresh compute action ID" in diag.repair_hint
    for helper in ("zip", "enumerate", "date_diff_days", "join", "int", "replace", "parse_date",
                   "fromisoformat", "strptime", "days_between"):
        assert helper in diag.repair_hint
    assert "untrusted boom marker" not in diag.summary
    assert "untrusted boom marker" not in diag.repair_hint
    assert diag.details["untrusted_observation"] == raw
    assert "untrusted boom marker" not in str({k: v for k, v in diag.details.items() if k != "untrusted_observation"})

    data_shaped = diagnose_action_failure("compute", "ComputeError: access denied while evaluating input")
    assert data_shaped.failure_class == "compute_expression"
    timeout = diagnose_action_failure("compute", "timed out", receipt={"status": "failed"})
    assert timeout.failure_class == "transient_timeout"


def test_failed_compute_dependency_gets_skip_diagnostic():
    bad_plan = {"actions": [
        {"type": "compute", "id": "calc", "expression": "missing + 1", "inputs": {}},
        {"type": "run_step", "id": "read", "task": "read evidence", "site": "one.test", "depends_on": ["calc"]},
        {"type": "finish", "id": "done", "result": {"x": "@read.output"}, "depends_on": ["read"], "sources": ["read"]},
    ]}
    stop = {"actions": [{"type": "abstain", "id": "stop", "result": {}, "reason": "done"}]}
    state = {"i": 0}

    def complete(model, system, prompt, json_schema=None, timeout_s=180):
        response = bad_plan if state["i"] == 0 else stop
        state["i"] += 1
        return {"json": response, "text": "", "usd": 0.0, "latency_s": 0.0, "attempts": 1}

    result = triage("evidence", complete=complete, solve_step=lambda s, m, **kw: receipt(s, "x"))
    skipped = next(t for t in result.traces if t["action_id"] == "read")
    assert skipped["status"] == "skipped"
    diagnostic = skipped["diagnostic"]
    assert diagnostic["class"] == "compute_expression"
    assert diagnostic["details"]["failed_compute_id"] == "calc"
    assert "fresh compute action with a new ID" in diagnostic["hint"]
    assert "Do not reference" in diagnostic["hint"]


# --------------------------------------------------------------------------- structured absence


def _absence_run(evidence):
    plan = {"actions": [
        {"type": "run_step", "id": "search", "task": "search the catalog", "site": "one.test",
         "start_url": "http://one.test/"},
        {"type": "finish", "id": "done", "result": {"found": False}, "depends_on": ["search"], "sources": ["search"]},
    ]}
    return triage('Does "Product A" exist?', complete=single_plan_complete(plan),
                  solve_step=lambda s, m, **kw: receipt(s, {"records": []}, evidence=evidence))


def test_structured_absence_verified_with_matching_target_allows_false():
    result = _absence_run({"absence_verified": True, "absence_target": "Product A"})
    assert result.status == "completed"
    assert result.result == {"found": False}


@pytest.mark.parametrize("evidence", [
    {"absence_verified": True, "absence_target": "Product B"},
    {"absence_verified": False, "absence_target": "Product A"},
    {"absence_verified": True},
])
def test_structured_absence_requires_true_verdict_and_matching_target(evidence):
    result = _absence_run(evidence)
    assert result.status == "abstained"
    assert "ungrounded" in (result.reason or "")


# --------------------------------------------------------------------------- external-block propagation


def _external_then_abstain_plan(payload):
    return [
        {"actions": [
            {"type": "run_step", "id": "read", "task": "read the blocked page", "site": "one.test",
             "start_url": "http://one.test/"},
        ]},
        {"actions": [
            {"type": "abstain", "id": "stop", "result": payload, "reason": "the site is externally blocked"},
        ]},
    ]


def test_external_block_survives_ungrounded_literal_abstain_payload():
    result = triage(
        "read the blocked page",
        complete=sequence_planner(_external_then_abstain_plan({"found": False})),
        solve_step=lambda spec, model, **kw: external_receipt(spec),
        plan_reuse=False,
    )
    assert result.status == "abstained"
    assert result.result is None
    assert "withheld" in (result.reason or "")
    assert result.metadata["external"] is True
    assert "bot_challenge" in result.metadata["external_reason"]
    assert "403" in result.metadata["external_reason"]
    assert result.metadata["blocked_hosts"] == ["one.test"]
    abstain_trace = next(trace for trace in result.traces if trace["action_type"] == "abstain")
    assert abstain_trace["status"] == "failed"


def test_external_block_survives_no_progress_abstention():
    plan = {"actions": [
        {"type": "run_step", "id": "read", "task": "read the blocked page", "site": "one.test",
         "start_url": "http://one.test/"},
    ]}
    result = triage(
        "read the blocked page",
        complete=single_plan_complete(plan),
        solve_step=lambda spec, model, **kw: external_receipt(spec),
        no_progress_turns=1,
        plan_reuse=False,
    )
    assert result.status == "abstained"
    assert result.result is None
    assert result.metadata["no_progress"]["consecutive_turns"] == 1
    assert result.metadata["external"] is True
    assert "bot_challenge" in result.metadata["external_reason"]
    assert result.metadata["blocked_hosts"] == ["one.test"]


def test_mixed_external_and_internal_leaf_failures_do_not_propagate_external_metadata():
    plans = [
        {"actions": [
            {"type": "run_step", "id": "external", "task": "read the blocked page", "site": "one.test",
             "start_url": "http://one.test/"},
            {"type": "run_step", "id": "internal", "task": "read the mirror", "site": "two.test",
             "start_url": "http://two.test/"},
        ]},
        {"actions": [
            {"type": "abstain", "id": "stop", "result": {"found": False}, "reason": "no evidence"},
        ]},
    ]

    def solve(spec, model, **kw):
        if spec.id == "external":
            return external_receipt(spec)
        return receipt(spec, None, status="failed", verified=False)

    result = triage(
        "read the page",
        complete=sequence_planner(plans),
        solve_step=solve,
        plan_reuse=False,
    )
    assert result.status == "abstained"
    assert result.result is None
    assert result.metadata.get("external") is not True
    assert "external_reason" not in result.metadata


# --------------------------------------------------------------------------- call/create action interfaces


def test_identity_bindings_are_per_slot_and_global_identity_does_not_vouch_for_other_params():
    from atlas.contract import StepSpec

    spec = StepSpec(id="leaf", task="open detail", site="one.test", start_url="http://one.test/detail")
    base = receipt(spec, {"heading": "chair"})
    base.evidence = {"identity_bindings": [{"slot": "item", "target_token": "chair", "path": "h1"}]}
    assert CompassEngine._param_value_reflected("chair", base, "item") is True
    assert CompassEngine._param_value_reflected("chair", base, "other") is False

    wrong_slot = receipt(spec, {"heading": "chair"})
    wrong_slot.evidence = {"identity_bindings": [{"slot": "other", "target_token": "chair", "path": "h1"}]}
    assert CompassEngine._param_value_reflected("chair", wrong_slot, "item") is False

    global_wrong = receipt(spec, {"heading": "table"})
    global_wrong.evidence = {"identity_bound": True, "identity_target": "chair"}
    assert CompassEngine._param_value_reflected("table", global_wrong, "item") is False

    global_match = receipt(spec, {})
    global_match.evidence = {"identity_bound": True, "identity_target": "chair"}
    assert CompassEngine._param_value_reflected("chair", global_match, "item") is True

    titled = receipt(spec, {})
    titled.final_title = "Red Chair - Example Shop"
    assert CompassEngine._param_value_reflected("Red Chair", titled, "item") is True


class FakeRegistry:
    def inspect_site(self, host, refresh=False):
        from atlas.compass.site_registry import SiteReport
        return SiteReport(host=host, mapped=False, base_url=f"http://{host}/")

    def ensure_map(self, host, start_url=None, stale=False):
        return {"site": host, "version": 1}, {"mapped": True, "cached": True, "cost": 0.0, "error": None, "external": None}


def test_compass_engine_end_to_end_release_comparison_labels_finish_grounded():
    plan = {"actions": [
        {"type": "run_step", "id": "go-release", "task": "read the go1.20 release date",
         "site": "go.test", "start_url": "http://go.test/release", "task_kind": "extract_value"},
        {"type": "run_step", "id": "curl-release", "task": "read the curl version 8.0.0 release date",
         "site": "curl.test", "start_url": "http://curl.test/releases", "task_kind": "extract_value"},
        {"type": "compute", "id": "calc",
         "expression": (
             '{"earlier_release": "go1.20" if go["date"] < curl["date"] else "curl 8.0.0", '
             '"gap_days": days_between(curl["date"], go["date"])}'
         ),
         "inputs": {"go": "@go-release.output", "curl": "@curl-release.output"},
         "depends_on": ["go-release", "curl-release"]},
        {"type": "finish", "id": "done",
         "result": {"earlier_release": "@calc.output.earlier_release", "gap_days": "@calc.output.gap_days"},
         "depends_on": ["calc"], "sources": ["go-release", "curl-release", "calc"]},
    ]}
    outputs = {
        "go-release": {"date": "2023-02-01"},
        "curl-release": {"date": "2023-03-20"},
    }

    def solve(spec, model, **kw):
        return receipt(spec, outputs[spec.id], evidence={"requests": [{"method": "GET", "url": spec.start_url}]})

    goal = (
        "Find the release date of curl version 8.0.0 on http://curl.test/releases and the release date of "
        "go1.20 (the base 1.20 release, not 1.20.x) on http://go.test/release. Then compute the exact number "
        "of calendar days between those two release dates and state which one was released earlier. "
        "Return JSON with keys: earlier_release, gap_days."
    )
    engine = CompassEngine(complete=single_plan_complete(plan), solve_step=solve, registry=FakeRegistry())
    result = engine.run(GoalSpec(goal))

    assert result.status == "completed", result.reason
    assert result.result == {"earlier_release": "go1.20", "gap_days": 47}


def seed_created_shape(spec, tmp_path, slots):
    script = tmp_path / ("created_" + spec.id.replace("-", "_") + ".py")
    script.write_text("def run(page, params):\n    return params\n", encoding="utf-8")
    contract = {"task_kind": spec.task_kind, "effect_class": spec.effect_class, "start_url": spec.start_url}
    key = store.save_shape(spec.site, "read PEP {pep} metadata", None, slots, str(script),
                           {"kind": "str"}, spec.task, step_contract=contract)
    store.index_task(spec.site, spec.task, key, dict(slots), {"kind": "str", "_start_url": spec.start_url})
    return key


def test_create_action_persists_unambiguous_declared_param_interface(isolated_store, tmp_path):
    slots = {"pep": "8", "created_header": "Created", "author_header": "Author"}
    created = []

    def solve(spec, model, **kw):
        key = seed_created_shape(spec, tmp_path, slots)
        created.append((spec, key))
        return receipt(spec, "created", evidence={"requests": [{"method": "GET", "url": spec.start_url}]})

    create = {"actions": [
        {"type": "create_action", "id": "make", "site": "pep.test", "start_url": "http://pep.test/8",
         "task": "read PEP 8 metadata", "task_kind": "extract_value", "params": {"pep_number": "8"}},
        {"type": "finish", "id": "done", "result": {"answer": "@make.output"}, "depends_on": ["make"], "sources": ["make"]},
    ]}
    engine = CompassEngine(complete=single_plan_complete(create), solve_step=solve, registry=FakeRegistry())
    result = engine.run(GoalSpec("create a reusable PEP metadata action"))
    assert result.status == "completed", result.reason
    spec, shape_key = created[0]
    contract_key = output_contract_key(spec)
    persisted = store.get_action_interface(spec.site, shape_key, contract_key)
    assert persisted is not None
    assert persisted["param_aliases"] == {"pep_number": "pep"}
    assert persisted["fixed_params"] == {"author_header": "Author", "created_header": "Created"}
    signature = engine.values["make"]["action"]["signature"]
    assert signature["declared_params"] == {"pep_number": "8"}
    assert signature["param_aliases"] == {"pep_number": "pep"}
    aid = actions_api.action_id_for(spec.site, shape_key)
    assert engine._created_action_signatures[aid]["declared_params"] == {"pep_number": "8"}


def test_ambiguous_create_action_interface_is_not_persisted(isolated_store, tmp_path):
    slots = {"pep": "8", "alternate_pep": "8", "created_header": "Created"}
    created = []

    def solve(spec, model, **kw):
        key = seed_created_shape(spec, tmp_path, slots)
        created.append((spec, key))
        return receipt(spec, "created", evidence={"requests": [{"method": "GET", "url": spec.start_url}]})

    create = {"actions": [
        {"type": "create_action", "id": "make", "site": "pep.test", "start_url": "http://pep.test/8",
         "task": "read PEP 8 metadata", "task_kind": "extract_value", "params": {"pep_number": "8"}},
        {"type": "finish", "id": "done", "result": {"answer": "@make.output"}, "depends_on": ["make"], "sources": ["make"]},
    ]}
    engine = CompassEngine(complete=single_plan_complete(create), solve_step=solve, registry=FakeRegistry())
    result = engine.run(GoalSpec("create an ambiguous PEP metadata action"))
    assert result.status == "completed", result.reason
    spec, shape_key = created[0]
    assert store.get_action_interface(spec.site, shape_key, output_contract_key(spec)) is None
    signature = engine.values["make"]["action"]["signature"]
    assert signature["donor_value_only"] is True
    assert "declared_params" not in signature


def test_repeated_create_action_does_not_replace_verified_interface_with_new_aliases(isolated_store, tmp_path):
    slots = {"pep": "8", "created_header": "Created", "author_header": "Author"}
    created = []

    def solve(spec, model, **kw):
        key = seed_created_shape(spec, tmp_path, slots)
        created.append((spec, key))
        return receipt(spec, "created", evidence={"requests": [{"method": "GET", "url": spec.start_url}]})

    def create_plan(param_name):
        return {"actions": [
            {"type": "create_action", "id": "make", "site": "pep.test", "start_url": "http://pep.test/8",
             "task": "read PEP 8 metadata", "task_kind": "extract_value", "params": {param_name: "8"}},
            {"type": "finish", "id": "done", "result": {"answer": "@make.output"}, "depends_on": ["make"], "sources": ["make"]},
        ]}

    first = CompassEngine(complete=single_plan_complete(create_plan("pep_number")), solve_step=solve, registry=FakeRegistry())
    first_result = first.run(GoalSpec("create the first PEP metadata action"))
    assert first_result.status == "completed", first_result.reason
    spec, shape_key = created[0]
    contract_key = output_contract_key(spec)
    persisted = store.get_action_interface(spec.site, shape_key, contract_key)
    assert persisted is not None and persisted["param_aliases"] == {"pep_number": "pep"}

    second = CompassEngine(complete=single_plan_complete(create_plan("version")), solve_step=solve, registry=FakeRegistry())
    second_result = second.run(GoalSpec("create the PEP metadata action again"))
    assert second_result.status == "completed", second_result.reason
    persisted = store.get_action_interface(spec.site, shape_key, contract_key)
    assert persisted is not None and persisted["param_aliases"] == {"pep_number": "pep"}
    assert "version" not in persisted.get("param_aliases", {})


def test_rejected_planner_batch_does_not_poison_unused_action_ids(isolated_store):
    turns = [
        {"actions": [
            {"type": "run_step", "id": "step-1", "site": "one.test", "start_url": "http://one.test/a",
             "task": "read a", "task_kind": "extract_value"},
            {"type": "compute", "id": "calc-1", "expression": "int(x) + 1",
             "inputs": {"x": "@step-1.output"}, "depends_on": ["step-1"]},
            {"type": "finish", "id": "done", "result": {"answer": "@calc-1.output"},
             "depends_on": ["calc-1"], "sources": ["calc-1"]},
        ]},
        # Turn 2 accidentally reuses skipped id 'calc-1', so the entire batch is rejected.
        # Its fresh id 'step-2' must NOT be poisoned into _used_action_ids.
        {"actions": [
            {"type": "run_step", "id": "step-2", "site": "one.test", "start_url": "http://one.test/b",
             "task": "read b", "task_kind": "extract_value"},
            {"type": "compute", "id": "calc-1", "expression": "int(x) + 1",
             "inputs": {"x": "@step-2.output"}, "depends_on": ["step-2"]},
        ]},
        # Turn 3 fixes calc-1 -> calc-2 while keeping step-2 (which never executed).
        {"actions": [
            {"type": "run_step", "id": "step-2", "site": "one.test", "start_url": "http://one.test/b",
             "task": "read b", "task_kind": "extract_value"},
            {"type": "compute", "id": "calc-2", "expression": "int(x) + 1",
             "inputs": {"x": "@step-2.output"}, "depends_on": ["step-2"]},
            {"type": "finish", "id": "done", "result": {"answer": "@calc-2.output"},
             "depends_on": ["calc-2"], "sources": ["calc-2"]},
        ]},
    ]
    idx = {"n": 0}

    def planner(model, system, prompt, **kw):
        out = turns[min(idx["n"], len(turns) - 1)]
        idx["n"] += 1
        return {"json": out, "text": "", "usd": 0.0, "latency_s": 0.0}

    def solve(spec, model, **kw):
        if spec.id == "step-1":
            return receipt(spec, None, ok=False, status="failed", errors=["transient fail"])
        return receipt(spec, "41", evidence={"requests": [{"method": "GET", "url": spec.start_url}]})

    engine = CompassEngine(complete=planner, solve_step=solve, registry=FakeRegistry())
    result = engine.run(GoalSpec("read b and add 1"))
    assert result.status == "completed", result.reason
    assert result.result == {"answer": 42}


def test_oversized_inspect_site_never_wipes_planner_observations():
    import json  # noqa: PLC0415

    huge_actions = [
        {"action_id": f"books.test:shape-{i}", "shape": f"read category {i}", "callable": True, "verified": True,
         "when_to_use": "read books " * 20, "slot_locations": {"huge": "x" * 2000},
         "params": {"category": {"type": "str", "example": f"cat-{i}", "parameterisable": True}}}
        for i in range(40)
    ]
    compact = CompassEngine._compact_inspect_site_output({
        "host": "books.test", "mapped": True, "actions": huge_actions, "templates": [],
    })
    assert compact["callable_action_count"] == 40
    assert len(compact["actions"]) == 12
    assert "slot_locations" not in compact["actions"][0]

    ctx = {
        "goal": "find book",
        "observations_newest_last": [{"id": "inspect-1", "type": "inspect_site", "status": "ok",
                                      "host": "books.test", "output": {"blob": "x" * 40000}}],
        "already_verified_facts": [],
    }
    serialized = CompassEngine._serialize_planner_context(ctx)
    parsed = json.loads(serialized)
    assert len(parsed["observations_newest_last"]) == 1
    assert parsed["observations_newest_last"][0]["id"] == "inspect-1"
