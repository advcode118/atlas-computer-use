"""Scalar output_schema type validation."""

import math

import pytest

from atlas import scriptgen as sg
from atlas.contract import (StepSpec, coerce_records_schema_types, coerce_scalar_schema_value, normalized_output_schema,
                            output_contract_key, validate_output_contract, validate_output_keys, validate_schema_types)


@pytest.mark.parametrize(("kind", "value"), [
    ("integer", 0),
    ("integer", -42),
    ("number", 0),
    ("number", -42.5),
    ("boolean", True),
    ("boolean", False),
    ("string", ""),
    ("string", "answer"),
])
def test_scalar_schema_accepts_exact_json_types(kind, value):
    schema = {"type": kind}
    assert validate_output_keys(value, schema) is None
    assert validate_schema_types(value, schema) is None
    assert validate_output_contract(value, schema) is None


@pytest.mark.parametrize(("kind", "value"), [
    ("integer", True),
    ("integer", False),
    ("integer", 1.0),
    ("integer", "4"),
    ("integer", "not a number"),
    ("integer", None),
    ("number", True),
    ("number", False),
    ("number", "4.5"),
    ("number", "not a number"),
    ("number", None),
    ("number", math.inf),
    ("number", -math.inf),
    ("number", math.nan),
    ("boolean", 1),
    ("boolean", 0),
    ("boolean", "true"),
    ("boolean", None),
    ("string", 1),
    ("string", 1.5),
    ("string", False),
    ("string", None),
])
def test_scalar_schema_rejects_wrong_json_types(kind, value):
    schema = {"type": kind}
    expected = f"not schema type {kind}"
    why = validate_output_contract(value, schema)
    assert why and expected in why
    why = validate_schema_types(value, schema)
    assert why and expected in why
    why = validate_output_keys(value, schema)
    assert why and expected in why


@pytest.mark.parametrize("container", [{}, [], [{"x": 1}]])
def test_scalar_schema_still_rejects_containers_structurally(container):
    schema = {"type": "integer"}
    why = validate_output_keys(container, schema)
    assert why and "must be a scalar" in why
    why = validate_schema_types(container, schema)
    assert why and "not schema type integer" in why


@pytest.mark.parametrize(("alias", "canonical", "good", "bad"), [
    ("int", "integer", 4, "4"),
    ("float", "number", 4.5, True),
    ("double", "number", 4.5, "4.5"),
    ("decimal", "number", 4.5, False),
    ("bool", "boolean", False, 0),
    ("str", "string", "text", 1),
])
def test_scalar_schema_type_aliases_use_the_same_validation(alias, canonical, good, bad):
    schema = {"type": alias}
    assert validate_output_contract(good, schema) is None
    why = validate_output_contract(bad, schema)
    assert why and f"not schema type {canonical}" in why


def test_scalar_schema_validation_is_case_insensitive_and_stripped():
    assert validate_output_contract(4, {"type": " INTEGER "}) is None
    assert validate_output_contract(True, {"type": " INTEGER "}) is not None


def test_nonscalar_or_missing_schema_is_unchanged():
    assert validate_output_contract("anything", None) is None
    assert validate_output_contract("anything", {}) is None
    assert validate_output_contract(True, {"type": "unknown"}) is None


@pytest.mark.parametrize(("kind", "bad"), [
    ("integer", True),
    ("integer", 1.0),
    ("number", False),
    ("number", math.nan),
    ("boolean", 1),
    ("string", 1),
])
def test_object_field_type_rules_are_unchanged(kind, bad):
    schema = {"properties": {"value": {"type": kind}}, "required": ["value"]}
    assert validate_output_contract({"value": bad}, schema) is not None


def test_scriptgen_grounding_enforces_scalar_output_schema_before_verification():
    spec = StepSpec(task="How many items?", site="example.test", output_schema={"type": "integer"})
    res = {
        "answer": "not a number",
        "final_url": "https://example.test/items",
        "final_text": "not a number",
        "full_text": "not a number",
        "final_title": "Items",
        "final_links": [],
        "requests": [],
        "evidence": [],
    }

    why = sg.grounding(res, "example.test", spec)

    assert why and "not schema type integer" in why


def test_normalized_output_schema_distinguishes_scalar_types():
    integer = normalized_output_schema({"type": "integer"})
    string = normalized_output_schema({"type": "string"})

    assert integer["scalar_type"] == "integer"
    assert integer["scalar_types"] == ["integer"]
    assert string["scalar_type"] == "string"
    assert integer != string
    assert normalized_output_schema({"type": " INT "})["scalar_type"] == "integer"
    assert normalized_output_schema({"type": "object"})["scalar_type"] is None
    assert normalized_output_schema({"type": "array"})["scalar_type"] is None
    nullable = normalized_output_schema({"type": ["integer", "null"]})
    assert nullable["scalar_type"] is None
    assert nullable["scalar_types"] == ["integer", "null"]


def test_output_contract_key_treats_blank_components_as_absent():
    base = {"task": "How many items?"}
    assert output_contract_key(base) == ""
    for blank in (
        {"output_schema": {}},
        {"postcondition": {}},
        {"answer_format": ""},
        {"answer_format": "   \t\n"},
        {"output_schema": {}, "postcondition": {}, "answer_format": "   "},
    ):
        task = dict(base, **blank)
        assert output_contract_key(task) == output_contract_key(base)

    assert output_contract_key(dict(base, answer_format="json")) != output_contract_key(base)
    assert output_contract_key(dict(base, output_schema={"type": "integer"})) != output_contract_key(base)


@pytest.mark.parametrize(("schema", "good_values", "bad_values"), [
    ({"type": ["integer", "null"]}, [4, None], ["bad", 4.5, True, {}, []]),
    ({"type": ["int", "null"]}, [4, None], ["bad", 4.5]),
    ({"anyOf": [{"type": "integer"}, {"type": "null"}]}, [4, None], ["bad", 4.5]),
    ({"oneOf": [{"type": "integer"}, {"type": "null"}]}, [4, None], ["bad", 4.5]),
    ({"type": "null"}, [None], [5, "null", False, {}, []]),
])
def test_nullable_and_union_scalar_schemas_validate_fail_closed(schema, good_values, bad_values):
    for good in good_values:
        assert validate_output_keys(good, schema) is None
        assert validate_schema_types(good, schema) is None
        assert validate_output_contract(good, schema) is None
    for bad in bad_values:
        assert validate_output_keys(bad, schema) is not None
        assert validate_schema_types(bad, schema) is not None
        assert validate_output_contract(bad, schema) is not None


def test_oneof_scalar_schema_rejects_values_matching_multiple_branches():
    schema = {"oneOf": [{"type": "integer"}, {"type": "number"}]}
    assert validate_output_contract(4, schema) is not None
    assert validate_output_contract(4.5, schema) is None


def test_malformed_union_scalar_schemas_fail_closed():
    for schema in (
        {"type": []},
        {"type": ["integer", "unknown"]},
        {"type": ["integer", 4]},
        {"anyOf": []},
        {"anyOf": [{"type": "integer"}, {"properties": {}}]},
        {"oneOf": [{"type": "integer"}, "null"]},
    ):
        assert validate_output_contract(None, schema) is not None
        assert validate_output_contract(4, schema) is not None


def test_coerce_scalar_schema_value_strictly_covers_numeric_and_boolean_strings():
    assert coerce_scalar_schema_value("42", {"type": "integer"}) == 42
    assert coerce_scalar_schema_value(" -42 ", {"type": "integer"}) == -42
    assert coerce_scalar_schema_value("-3.5", {"type": "number"}) == -3.5
    assert coerce_scalar_schema_value("2e3", {"type": "float"}) == 2000
    assert coerce_scalar_schema_value("true", {"type": "boolean"}) is True
    assert coerce_scalar_schema_value(" FALSE ", {"type": "bool"}) is False
    assert coerce_scalar_schema_value("42", {"type": ["integer", "null"]}) == 42
    assert coerce_scalar_schema_value("42", {"anyOf": [{"type": "integer"}, {"type": "null"}]}) == 42


def test_coerce_scalar_schema_value_preserves_large_integer_precision_for_number_schema():
    token = "9007199254740993"
    schema = {"type": "number"}
    coerced = coerce_scalar_schema_value(token, schema)

    assert coerced == 9007199254740993
    assert type(coerced) is int
    assert validate_output_contract(coerced, schema) is None

    res = {"answer": token}
    sg._coerce_scalar_schema_answer(res, schema)
    assert res["answer"] == 9007199254740993
    assert type(res["answer"]) is int

    replacement, why = sg._scalar_quote_replacement("0", token, schema)
    assert why is None
    assert replacement == 9007199254740993
    assert type(replacement) is int


def test_number_schema_accepts_large_python_ints_without_overflow():
    huge = 10**10000

    assert validate_schema_types(huge, {"type": "number"}) is None
    assert validate_output_contract(huge, {"type": "number"}) is None


def test_numeric_coercion_bounds_scientific_notation_expansion():
    schema = {"type": "number"}
    assert coerce_scalar_schema_value("1e300", schema) == 10**300

    for token in ("1e310", "1e10000"):
        assert coerce_scalar_schema_value(token, schema) == token
        assert validate_output_contract(token, schema) is not None


def test_record_numeric_coercion_bounds_scientific_notation_expansion():
    schema = {"properties": {"n": {"type": "number"}}}
    accepted = [{"n": "1e300"}]
    coerce_records_schema_types(accepted, schema)
    assert accepted == [{"n": 10**300}]

    for token in ("1e310", "1e10000"):
        rows = [{"n": token}]
        coerce_records_schema_types(rows, schema)
        assert rows == [{"n": token}]


def test_coerce_scalar_schema_value_leaves_nonmatching_or_ambiguous_strings_untouched():
    unchanged = [
        ("4.0", {"type": "integer"}),
        ("42 items", {"type": "integer"}),
        ("yes", {"type": "boolean"}),
        ("1", {"type": "boolean"}),
        ("nan", {"type": "number"}),
        ("inf", {"type": "number"}),
        ("42", {"type": "string"}),
        ("42", {"type": ["string", "integer"]}),
        ("42", {"type": "object"}),
        ("42", None),
    ]
    for value, schema in unchanged:
        assert coerce_scalar_schema_value(value, schema) == value
    assert validate_output_contract("yes", {"type": "boolean"}) is not None
