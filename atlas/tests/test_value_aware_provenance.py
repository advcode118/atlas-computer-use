import pytest

from atlas.compass.compute import ComputeError, evaluate, evaluate_with_provenance
from atlas.compass.engine import CompassEngine
from atlas.compass.models import CompassAction


def _rows():
    return [
        {"unit": "", "quantity": "alpha particle-electron mass ratio"},
        {"unit": "kg", "quantity": "alpha particle mass"},
    ]


def _origins():
    return [
        {"unit": frozenset(), "quantity": frozenset({"rows.0.quantity"})},
        {"unit": frozenset({"rows.1.unit"}), "quantity": frozenset({"rows.1.quantity"})},
    ]


def _engine_with_compute_rows(row_provenance):
    rows = _rows()
    engine = CompassEngine()
    engine.values["rows-step"] = {
        "status": "ok",
        "type": "compute",
        "output": rows,
        "provenance": row_provenance,
        "origin_shape": _origins(),
    }
    return engine, rows


def _compute_provenance(engine, rows, expression):
    action = CompassAction(
        type="compute",
        id="calc",
        expression=expression,
        inputs={"rows": "@rows-step.output"},
    )
    return engine._compute_provenance(action, {"rows": rows}, evaluate(expression, {"rows": rows}))[0]


def test_variadic_min_max_accept_scalars_and_keep_numeric_text_refusal():
    assert evaluate("max(a, b)", {"a": 13, "b": 83}) == 83
    assert evaluate("min(a, b, c)", {"a": 13, "b": 83, "c": 21}) == 13
    assert evaluate("max(rows, 'x')", {"rows": [{"x": 13}, {"x": 83}]}) == {"x": 83}

    with pytest.raises(ComputeError, match="number-like text"):
        evaluate("max(a, b)", {"a": "8400", "b": "14511"})
    with pytest.raises(ComputeError, match="number-like text"):
        evaluate("max(rows)", {"rows": ["8400", "14511"]})


def test_structured_compute_input_provenance_filters_out_unused_constant_subpath():
    engine, rows = _engine_with_compute_rows([
        {"unit": "C", "quantity": "G"},
        {"unit": "G", "quantity": "G"},
    ])
    assert _compute_provenance(engine, rows, "pluck(where(rows, 'unit', '!=', ''), 'unit')") == "G"


def test_mixed_container_ungrounded_part_stays_ungrounded_when_used():
    engine, rows = _engine_with_compute_rows([
        {"unit": "U", "quantity": "G"},
        {"unit": "G", "quantity": "G"},
    ])
    assert _compute_provenance(engine, rows, "first(where(rows, 'unit', '==', ''))['unit']") == "U"

    analysis = evaluate_with_provenance(
        "where(rows, 'quantity', 'contains', 'alpha')",
        {"rows": rows},
        input_provenance={"rows": [{"unit": "U", "quantity": "G"}, {"unit": "G", "quantity": "G"}]},
        input_origins={"rows": _origins()},
    )
    assert analysis.provenance[0]["unit"] == "U"
    assert analysis.provenance[0]["quantity"] == "G"

    predicate_analysis = evaluate_with_provenance(
        "where(rows, 'unit', '!=', '')",
        {"rows": rows},
        input_provenance={"rows": [{"unit": "U", "quantity": "G"}, {"unit": "G", "quantity": "G"}]},
        input_origins={"rows": _origins()},
    )
    assert predicate_analysis.provenance == "U"


def test_len_counts_row_presence_not_every_defaulted_field():
    analysis = evaluate_with_provenance(
        "len(rows)",
        {"rows": _rows()},
        input_provenance={"rows": [
            {"unit": "C", "quantity": "G"},
            {"unit": "G", "quantity": "G"},
        ]},
        input_origins={"rows": _origins()},
    )
    assert analysis.value == 2
    assert analysis.provenance == "G"


def test_len_rejects_duplicate_rows_without_independent_cardinality_origins():
    rows = [{"quantity": "same"}, {"quantity": "same"}]
    analysis = evaluate_with_provenance(
        "len(rows)",
        {"rows": rows},
        input_provenance={"rows": [{"quantity": "G"}, {"quantity": "G"}]},
        input_origins={"rows": [frozenset({"same.row"}), frozenset({"same.row"})]},
    )
    assert analysis.value == 2
    assert analysis.provenance == "U"


def _s8_engine_and_target():
    goal = (
        "On openaccess-api.clevelandart.org open /api/artworks?q=zxqvltatlantisnonexistent&limit=5 "
        "and determine whether the exact artwork target exists."
    )
    engine = CompassEngine()
    engine._goal_text = goal
    occurrences = engine._goal_existence_target_occurrences(goal)
    assert occurrences == [("zxqvltatlantisnonexistent", occurrences[0][1])]
    target = engine._finish_target_specs()[0]
    assert target["key"] == "zxqvltatlantisnonexistent"
    assert target["hosts"] == {"openaccess-api.clevelandart.org"}
    return engine, target


def _absence_receipt(query="zxqvltatlantisnonexistent", host="openaccess-api.clevelandart.org"):
    return {
        "final_url": f"https://{host}/api/artworks?q={query}&limit=5",
        "output": {"result_count": 0, "data_json": "[]"},
        "evidence": {},
    }


def test_zero_count_empty_serialized_data_is_verified_absence_evidence():
    engine, target = _s8_engine_and_target()
    receipt = _absence_receipt()
    assert engine._verified_absence_output(receipt["output"])
    assert engine._exact_query_absence_binding(target, receipt, {})
    assert engine._direct_leaf_covers_target(target, receipt, {}, [], action={}, all_targets=[target])


def test_absence_with_different_query_value_or_host_stays_unproven():
    engine, target = _s8_engine_and_target()
    different_query = _absence_receipt(query="atlantis")
    assert not engine._exact_query_absence_binding(target, different_query, {})
    assert not engine._direct_leaf_covers_target(target, different_query, {}, [], action={}, all_targets=[target])

    different_host = _absence_receipt(host="example.org")
    assert not engine._exact_query_absence_binding(target, different_host, {})
    assert not engine._direct_leaf_covers_target(target, different_host, {}, [], action={}, all_targets=[target])


def test_tautological_goal_label_conditional_stays_ungrounded():
    rows = [
        {"airport_name": "John F. Kennedy International Airport"},
        {"airport_name": "London Heathrow Airport"},
    ]
    analysis = evaluate_with_provenance(
        "map(rows, 'j', 'JFK' if j['airport_name'] else '')",
        {"rows": rows},
        input_provenance={"rows": "G"},
        input_origins={"rows": [frozenset({"jfk.name"}), frozenset({"lhr.name"})]},
        goal_text="Compare JFK, LHR, and SYD.",
    )
    assert analysis.value == ["JFK", "JFK"]
    assert analysis.provenance == ["U", "U"]
