"""Offline tests for the typed step contract and canonical execution receipts."""
import json

import pytest

from atlas.contract import (EFFECT_CLASSES, MAX_RECORD_FIELDS, MAX_RECORDS, RECEIPT_STATUSES, SCHEMA_VERSION,
                            TASK_KINDS, ExecutionReceipt, StepSpec, check_policy, check_postcondition, fold_text,
                            infer_output_type, normalize_effect_class, normalize_hrefs, normalize_task_kind,
                            observed_side_effects, receipt_from_solve, validate_records_grounding)


def spec(**overrides):
    data = {"task": "Extract the item title.", "site": "shop.example", "id": "task-1"}
    data.update(overrides)
    return StepSpec(**data)


def test_contract_constants_are_stable():
    assert SCHEMA_VERSION == 1
    assert TASK_KINDS == ("extract_value", "extract_records", "navigate", "mutate")
    assert EFFECT_CLASSES == ("read_only", "session_write", "external_commit")
    assert RECEIPT_STATUSES == ("ok", "failed", "abstained", "blocked_policy", "external", "needs_sign_in")
    assert MAX_RECORDS == 5000
    assert MAX_RECORD_FIELDS == 12


@pytest.mark.parametrize("value", [None, "", "   "])
def test_normalize_task_kind_defaults(value):
    assert normalize_task_kind(value) == "extract_value"


def test_normalize_task_kind_casefolds_and_strips():
    assert normalize_task_kind("  EXTRACT_RECORDS ") == "extract_records"


@pytest.mark.parametrize("value", ["click", "extract-record", 1])
def test_normalize_task_kind_rejects_unknown_values(value):
    with pytest.raises(ValueError):
        normalize_task_kind(value)


@pytest.mark.parametrize("task_kind,expected", [
    ("extract_value", "read_only"),
    ("extract_records", "read_only"),
    ("navigate", "read_only"),
    ("mutate", "session_write"),
])
def test_normalize_effect_class_defaults_by_task_kind(task_kind, expected):
    assert normalize_effect_class(None, task_kind) == expected
    assert normalize_effect_class("", task_kind) == expected


def test_normalize_effect_class_casefolds_and_strips():
    assert normalize_effect_class(" EXTERNAL_COMMIT ", "mutate") == "external_commit"


@pytest.mark.parametrize("value", ["write", "session-write", 1])
def test_normalize_effect_class_rejects_unknown_values(value):
    with pytest.raises(ValueError):
        normalize_effect_class(value)


def test_fold_text_normalizes_whitespace_dashes_and_case():
    assert fold_text("  Total:\n\u221242\tand \u20131  ") == "total: -42 and -1"
    assert fold_text(None) == ""


def test_step_spec_defaults_and_normalization():
    s = spec(task_kind=" EXTRACT_RECORDS ", effect_class=" READ_ONLY ")
    assert s.task_kind == "extract_records"
    assert s.effect_class == "read_only"
    assert s.output_schema is None
    assert s.postcondition is None
    assert s.approved_commit is False


@pytest.mark.parametrize("field,value", [("task_kind", "wrong"), ("effect_class", "wrong")])
def test_step_spec_rejects_unknown_contract_strings(field, value):
    with pytest.raises(ValueError):
        spec(**{field: value})


@pytest.mark.parametrize("field", ["output_schema", "postcondition"])
def test_step_spec_rejects_non_dict_contract_objects(field):
    with pytest.raises(TypeError):
        spec(**{field: "not-a-dict"})


@pytest.mark.parametrize("field", ["approved_commit", "allow_mutation_retry"])
def test_step_spec_does_not_treat_truthy_strings_as_boolean_approval(field):
    with pytest.raises(TypeError):
        spec(**{field: "false"})


def test_from_task_defaults_mutation_to_session_write():
    s = StepSpec.from_task({"task": "Save the draft.", "task_kind": "mutate"})
    assert s.task_kind == "mutate"
    assert s.effect_class == "session_write"


def test_from_task_preserves_known_fields_and_ignores_unknown_keys():
    legacy = {
        "task": "Add one item to the cart.",
        "site": "shop.example",
        "start_url": "https://shop.example/start",
        "id": "cart-1",
        "task_kind": "mutate",
        "effect_class": "external_commit",
        "output_schema": {"fields": ["cart_total"], "min_items": 1},
        "postcondition": {"url_contains": "/cart"},
        "session_id": "session-1",
        "auth_state": "auth.json",
        "answer_format": "json",
        "approved_commit": True,
        "allow_mutation_retry": True,
        "unknown_future_key": "ignored",
    }
    s = StepSpec.from_task(legacy)
    assert s.to_task_dict() == {
        "task": "Add one item to the cart.",
        "site": "shop.example",
        "start_url": "https://shop.example/start",
        "id": "cart-1",
        "task_kind": "mutate",
        "effect_class": "external_commit",
        "output_schema": {"fields": ["cart_total"], "min_items": 1},
        "postcondition": {"url_contains": "/cart"},
        "session_id": "session-1",
        "auth_state": "auth.json",
        "answer_format": "json",
        "approved_commit": True,
        "allow_mutation_retry": True,
    }
    assert "unknown_future_key" not in s.to_task_dict()
    json.dumps(s.to_dict())


def test_from_task_returns_existing_spec_and_requires_task_text():
    s = spec()
    assert StepSpec.from_task(s) is s
    with pytest.raises(ValueError):
        StepSpec.from_task({"site": "shop.example"})
    with pytest.raises(TypeError):
        StepSpec.from_task("not a task")


def test_execution_receipt_round_trip_and_ok_property():
    receipt = ExecutionReceipt(
        task_id="task-1",
        site="shop.example",
        status="ok",
        verified=True,
        output={"title": "Alpha Widget"},
        output_type="dict",
        side_effects=[{"kind": "http_write", "method": "POST", "url": "https://shop.example/cart"}],
        evidence={"downloads": [{"filename": "invoice.pdf"}]},
        timing_s={"total": 1.25},
        errors=[],
    )
    assert receipt.ok is True
    assert ExecutionReceipt.from_dict(receipt.to_dict()) == receipt
    json.dumps(receipt.to_dict())


def test_execution_receipt_ok_requires_verified_ok_status():
    assert ExecutionReceipt(status="ok", verified=False).ok is False
    assert ExecutionReceipt(status="abstained", verified=True).ok is False


@pytest.mark.parametrize("kwargs", [
    {"schema_version": 2},
    {"status": "passed"},
    {"output_type": "list"},
    {"task_kind": "wrong"},
    {"effect_class": "wrong"},
])
def test_execution_receipt_fail_closed_validation(kwargs):
    with pytest.raises(ValueError):
        ExecutionReceipt(**kwargs)


def test_check_policy_blocks_unapproved_external_commit_exactly():
    s = spec(task_kind="mutate", effect_class="external_commit")
    assert check_policy(s) == "POLICY_BLOCKED: external_commit requires explicit approved_commit=True"


def test_check_policy_allows_approved_commit_and_non_external_effects():
    assert check_policy(spec(task_kind="mutate", effect_class="external_commit", approved_commit=True)) is None
    assert check_policy(spec(effect_class="read_only")) is None
    assert check_policy(spec(task_kind="mutate", effect_class="session_write")) is None


def test_observed_side_effects_normalizes_write_requests_and_mutations():
    res = {
        "requests": [
            ["POST", "https://shop.example/cart", False, True],
            ["GET", "https://shop.example/item", True, False],
            {"method": "put", "url": "https://shop.example/api/item"},
            {"method": "HEAD", "url": "https://shop.example/ping"},
            {"method": "POST"},
            ["DELETE"],
        ],
        "mutations": [{"kind": "dom_write", "target": "#cart"}],
    }
    assert observed_side_effects(res) == [
        {"kind": "http_write", "method": "POST", "url": "https://shop.example/cart", "sends_slot": True},
        {"kind": "http_write", "method": "PUT", "url": "https://shop.example/api/item"},
        {"kind": "dom_write", "target": "#cart"},
    ]


def test_observed_side_effects_handles_empty_or_malformed_input():
    assert observed_side_effects(None) == []
    assert observed_side_effects({}) == []
    assert observed_side_effects({"requests": [["OPTIONS", "https://x"]], "mutations": ["raw"]}) == []


def postcondition_failure(postcondition, res):
    return check_postcondition(spec(postcondition=postcondition), res)


def test_postcondition_absent_passes():
    assert check_postcondition(spec(), {}) is None


def test_postcondition_url_contains_is_case_insensitive():
    res = {"final_url": "https://shop.example/Products/Alpha"}
    assert postcondition_failure({"url_contains": "/products/alpha"}, res) is None
    why = postcondition_failure({"url_contains": "/missing"}, res)
    assert why and "url_contains" in why and "/missing" in why


def test_postcondition_url_regex():
    res = {"final_url": "https://shop.example/item/123"}
    assert postcondition_failure({"url_regex": r"/item/\d+$"}, res) is None
    assert "url_regex" in postcondition_failure({"url_regex": r"/other/\d+$"}, res)
    assert "invalid regex" in postcondition_failure({"url_regex": "["}, res)


def test_postcondition_text_contains_single_and_list_with_folding():
    res = {"final_text": "Alpha Widget\nTotal: \u221242", "full_text": "In stock now"}
    assert postcondition_failure({"text_contains": "alpha widget"}, res) is None
    assert postcondition_failure({"text_contains": ["total: -42", "IN STOCK"]}, res) is None
    why = postcondition_failure({"text_contains": ["alpha widget", "missing"]}, res)
    assert why and "text_contains" in why and "missing" in why


def test_postcondition_not_text_contains():
    res = {"final_text": "Alpha Widget In stock", "full_text": ""}
    assert postcondition_failure({"not_text_contains": ["out of stock", "unavailable"]}, res) is None
    why = postcondition_failure({"not_text_contains": "IN STOCK"}, res)
    assert why and "not_text_contains" in why


def test_postcondition_min_and_max_items_apply_to_lists():
    res = {"answer": [{"a": "1"}, {"a": "2"}]}
    assert postcondition_failure({"min_items": 2, "max_items": 2}, res) is None
    assert "min_items" in postcondition_failure({"min_items": 3}, res)
    assert "max_items" in postcondition_failure({"max_items": 1}, res)
    assert postcondition_failure({"min_items": 3, "max_items": 1}, {"answer": "not a list"}) is None


def test_postcondition_rejects_malformed_values():
    res = {"final_url": "https://x", "final_text": "text", "answer": []}
    assert "url_contains" in postcondition_failure({"url_contains": 1}, res)
    assert "url_regex" in postcondition_failure({"url_regex": 1}, res)
    assert "text_contains" in postcondition_failure({"text_contains": [1]}, res)
    assert "not_text_contains" in postcondition_failure({"not_text_contains": [1]}, res)
    assert "min_items" in postcondition_failure({"min_items": True}, res)
    assert "max_items" in postcondition_failure({"max_items": "2"}, res)


def test_postcondition_require_side_effect():
    write = {"requests": [["POST", "https://shop.example/cart", False, False]]}
    assert postcondition_failure({"require_side_effect": True}, write) is None
    why = postcondition_failure({"require_side_effect": True}, {"requests": [["GET", "https://x", True, False]]})
    assert why and "require_side_effect" in why


def test_postcondition_reports_first_failure_in_contract_order():
    post = {"url_contains": "missing", "text_contains": "also missing"}
    why = postcondition_failure(post, {"final_url": "https://x", "final_text": ""})
    assert why and "url_contains" in why


def test_normalize_hrefs_extracts_full_and_path_query_forms():
    links = [
        ["Product", "HTTPS://Example.COM/Products/?q=1"],
        {"href": "/about/"},
        {"href": ""},
        ["broken"],
    ]
    hrefs = normalize_hrefs(links)
    assert "https://example.com/products/?q=1" in hrefs
    assert "https://example.com/products?q=1" in hrefs
    assert "/products/?q=1" in hrefs
    assert "/products?q=1" in hrefs
    assert "/about/" in hrefs
    assert "/about" in hrefs


PAGE_TEXT = fold_text("Alpha Widget\nPrice £10.00\nIn stock\nSKU A-123")


def valid_records():
    return [{"title": "Alpha Widget", "price": "£10.00"}]


def test_validate_records_grounding_accepts_grounded_records():
    assert validate_records_grounding(valid_records(), PAGE_TEXT) is None


@pytest.mark.parametrize("records,fragment", [
    (None, "non-empty list"),
    ("records", "non-empty list"),
    ([], "at least 1"),
    ([{}], "at least 1 field"),
    (["not-a-dict"], "record 0"),
])
def test_validate_records_grounding_rejects_malformed_record_lists(records, fragment):
    why = validate_records_grounding(records, PAGE_TEXT)
    assert why and fragment in why


def test_validate_records_grounding_enforces_global_record_cap():
    records = [{"title": "Alpha Widget"} for _ in range(MAX_RECORDS + 1)]
    why = validate_records_grounding(records, PAGE_TEXT)
    assert why and str(MAX_RECORDS) in why


def test_validate_records_grounding_enforces_field_cap_and_names():
    many = [{f"f{i}": "Alpha Widget" for i in range(MAX_RECORD_FIELDS + 1)}]
    why = validate_records_grounding(many, PAGE_TEXT)
    assert why and "record 0" in why and str(MAX_RECORD_FIELDS) in why
    assert "field name" in validate_records_grounding([{"": "Alpha Widget"}], PAGE_TEXT)
    assert "field name" in validate_records_grounding([{1: "Alpha Widget"}], PAGE_TEXT)


def test_validate_records_grounding_requires_consistent_fields_across_records():
    records = [{"title": "Alpha Widget", "price": "£10.00"}, {"title": "Alpha Widget"}]
    why = validate_records_grounding(records, PAGE_TEXT)
    assert why and "record 1" in why and "'price'" in why and "inconsistent" in why


def test_validate_records_grounding_schema_bounds_and_required_fields():
    schema = {"fields": ["title", "price"], "min_items": 1, "max_items": 2}
    assert validate_records_grounding(valid_records(), PAGE_TEXT, schema=schema) is None
    assert "min_items" in validate_records_grounding(valid_records(), PAGE_TEXT, schema={**schema, "min_items": 2})
    too_many = valid_records() + [{"title": "Alpha Widget", "price": "£10.00"}]
    assert "max_items" in validate_records_grounding(too_many * 2, PAGE_TEXT, schema=schema)
    missing = [{"title": "Alpha Widget"}]
    why = validate_records_grounding(missing, PAGE_TEXT, schema=schema)
    assert why and "record 0" in why and "'price'" in why and "required" in why


def test_validate_records_grounding_strict_fields_rejects_extra_fields():
    schema = {"fields": ["title"], "strict_fields": True}
    why = validate_records_grounding(valid_records(), PAGE_TEXT, schema=schema)
    assert why and "record 0" in why and "'price'" in why and "strict_fields" in why


@pytest.mark.parametrize("schema", [
    {"min_items": -1},
    {"max_items": True},
    {"fields": []},
    {"fields": ["title", "title"]},
    {"fields": ["title", ""]},
])
def test_validate_records_grounding_rejects_malformed_schema(schema):
    assert validate_records_grounding(valid_records(), PAGE_TEXT, schema=schema)


def test_validate_records_grounding_accepts_int_and_float_values_as_text():
    records = [{"price": 10.0, "stock": 2}]
    assert validate_records_grounding(records, fold_text("price 10.0 stock 2")) is None


@pytest.mark.parametrize("value", [True, False, None, ["£10.00"], {"price": "£10.00"}])
def test_validate_records_grounding_rejects_bool_null_and_nested_values(value):
    why = validate_records_grounding([{"price": value}], PAGE_TEXT)
    assert why and "record 0" in why and "'price'" in why


def test_validate_records_grounding_rejects_empty_values():
    why = validate_records_grounding([{"title": "   "}], PAGE_TEXT)
    assert why and "record 0" in why and "'title'" in why and "empty" in why
    why_all_empty = validate_records_grounding([{"title": "", "default": ""}], PAGE_TEXT)
    assert why_all_empty and "record 0" in why_all_empty and "empty" in why_all_empty
    # A literal empty optional table cell ("") is allowed when another field in the row is grounded.
    assert validate_records_grounding([{"title": "Alpha Widget", "default": ""}], PAGE_TEXT) is None
    # Whitespace-only cells are still rejected.
    why_ws = validate_records_grounding([{"title": "Alpha Widget", "default": "   "}], PAGE_TEXT)
    assert why_ws and "'default'" in why_ws and "empty" in why_ws


def test_validate_records_grounding_error_names_record_index_and_field():
    records = [{"title": "Alpha Widget"}, {"title": "Plausible But Absent"}]
    why = validate_records_grounding(records, PAGE_TEXT)
    assert why and "record 1" in why and "'title'" in why and "Plausible But Absent" in why


def test_validate_records_grounding_uses_final_title_downloads_and_evidence_quotes():
    assert validate_records_grounding([{"title": "Alpha Widget"}], "", final_title_folded="alpha widget") is None
    assert validate_records_grounding([{"size": "556288"}], "", download_vals={"556288"}) is None
    assert validate_records_grounding([{"quote": "Earlier Page Fact"}], "", evidence_quotes={"earlier page fact"}) is None


def test_validate_records_grounding_requires_the_whole_title_not_a_partial_title():
    why = validate_records_grounding([{"title": "Alpha"}], "", final_title_folded="alpha widget")
    assert why and "'title'" in why


def test_validate_records_grounding_uses_full_and_path_href_forms():
    links = [["Alpha", "https://shop.example/items/alpha-1?ref=home"]]
    assert validate_records_grounding(
        [{"url": "https://shop.example/items/alpha-1?ref=home"}], "", links) is None
    assert validate_records_grounding([{"url": "/items/alpha-1?ref=home"}], "", links) is None


def test_validate_records_grounding_normalizes_trailing_slashes_in_urls():
    links = [["Alpha", "https://shop.example/items/alpha-1"]]
    assert validate_records_grounding([{"url": "https://shop.example/items/alpha-1/"}], "", links) is None
    links = [["Alpha", "https://shop.example/items/alpha-1/"]]
    assert validate_records_grounding([{"url": "/items/alpha-1"}], "", links) is None


def test_validate_records_grounding_folded_page_text_match():
    records = [{"total": "Total: -42"}]
    assert validate_records_grounding(records, fold_text("TOTAL: \u221242")) is None


def test_infer_output_type():
    assert infer_output_type([]) == "records"
    assert infer_output_type({}) == "dict"
    assert infer_output_type("") == "str"
    assert infer_output_type(None) == "none"
    assert infer_output_type(1) == "none"


def solve_out(**overrides):
    out = {"answer": None, "shots": 0, "errors": [], "verified": False, "ok_run": False,
           "llm_calls": 0.0, "usd": 0.0, "latency_s": 0.0, "timing_s": {}}
    out.update(overrides)
    return out


@pytest.mark.parametrize("out,status", [
    ({"blocked_policy": True, "external": "captcha", "verified": True, "ok_run": True}, "blocked_policy"),
    ({"external": "captcha", "needs_sign_in": True, "verified": True, "ok_run": True}, "external"),
    ({"needs_sign_in": True, "verified": True, "ok_run": True}, "needs_sign_in"),
    ({"verified": True, "ok_run": True}, "ok"),
    ({"shots": 1}, "abstained"),
    ({"errors": ["grounding failed"]}, "abstained"),
    ({}, "failed"),
])
def test_receipt_from_solve_status_precedence(out, status):
    receipt = receipt_from_solve(spec(), solve_out(**out))
    assert receipt.status == status


def test_receipt_from_solve_never_leaks_unverified_answer():
    out = solve_out(answer="unverified secret", shots=1, errors=["not grounded"])
    receipt = receipt_from_solve(spec(), out)
    assert receipt.status == "abstained"
    assert receipt.output is None
    assert receipt.output_type == "none"


def test_receipt_from_solve_populates_verified_output_and_run_metadata():
    s = spec(task_kind="extract_records", session_id="spec-session")
    out = solve_out(
        answer=[{"title": "Alpha Widget"}],
        verified=True,
        ok_run=True,
        shots=1,
        llm_calls=1.5,
        usd=0.012345,
        latency_s=4.5,
        timing_s={"total": 4.5, "exec": 2.0},
        reuse="shape",
        shape_template="product",
        last_run={
            "final_url": "https://shop.example/items/alpha",
            "final_title": "Alpha Widget",
            "session_alive": True,
            "requests": [["POST", "https://shop.example/cart", False, False]],
            "downloads": [{"filename": "spec.pdf"}],
            "evidence": [{"label": "title", "quote": "Alpha Widget"}],
            "computation": {"op": "count", "computed_value": 1},
        },
    )
    receipt = receipt_from_solve(s, out)
    assert receipt.ok is True
    assert receipt.task_id == "task-1"
    assert receipt.site == "shop.example"
    assert receipt.task_kind == "extract_records"
    assert receipt.output == [{"title": "Alpha Widget"}]
    assert receipt.output_type == "records"
    assert receipt.final_url == "https://shop.example/items/alpha"
    assert receipt.final_title == "Alpha Widget"
    assert receipt.final_template == "product"
    assert receipt.session_id == "spec-session"
    assert receipt.session_alive is True
    assert receipt.side_effects == [
        {"kind": "http_write", "method": "POST", "url": "https://shop.example/cart"}]
    assert receipt.evidence["downloads"] == [{"filename": "spec.pdf"}]
    assert receipt.evidence["evidence"] == [
        {"label": "title", "quote": "Alpha Widget"},
        {"label": "page excerpt", "quote": "Alpha Widget", "value": None,
         "url": "https://shop.example/items/alpha"},
    ]
    assert receipt.evidence["computation"] == {"op": "count", "computed_value": 1}
    assert receipt.reuse_tier == "shape"
    assert receipt.llm_calls == 1.5
    assert receipt.usd == 0.012345
    assert receipt.latency_s == 4.5
    assert receipt.timing_s == {"total": 4.5, "exec": 2.0}
    assert ExecutionReceipt.from_dict(receipt.to_dict()) == receipt


def test_receipt_from_solve_site_override_runtime_session_and_errors():
    s = StepSpec.from_task({"task": "Extract", "id": "legacy-1", "site": "legacy.example", "session_id": "old"})
    out = solve_out(errors=["verifier failed"], session_id="runtime-session")
    receipt = receipt_from_solve(s, out, site="override.example")
    assert receipt.site == "override.example"
    assert receipt.session_id == "runtime-session"
    assert receipt.errors == ["verifier failed"]
    assert receipt.status == "abstained"


def test_receipt_from_solve_external_reason_and_blocked_output_are_safe():
    out = solve_out(external="captcha or unreachable", answer="do not return", errors=["site check"])
    receipt = receipt_from_solve({"task": "Extract", "site": "shop.example"}, out)
    assert receipt.status == "external"
    assert receipt.external == "captcha or unreachable"
    assert receipt.output is None


def test_receipt_from_solve_requires_dict_output_and_task():
    with pytest.raises(TypeError):
        receipt_from_solve(spec(), "not a dict")
    with pytest.raises(ValueError):
        receipt_from_solve({}, solve_out())


def test_extract_records_contract_rejects_scalars_and_enforces_count_bounds():
    assert validate_records_grounding("Alpha", "Alpha") == "records must be a non-empty list"
    schema = {"fields": ["name"], "min_items": 2, "max_items": 2}
    rows = [{"name": "Alpha"}, {"name": "Beta"}]
    assert validate_records_grounding(rows, "Alpha Beta", schema=schema) is None
    assert "min_items" in validate_records_grounding(rows[:1], "Alpha Beta", schema=schema)
    assert "max_items" in validate_records_grounding(rows * 2, "Alpha Beta", schema=schema)
