"""Single-generator comprehension sugar and its provenance contract."""

import pytest

from atlas.compass.compute import ComputeError, evaluate, evaluate_with_provenance, expand_expression
from atlas.compass.engine import PLANNER_SYSTEM, triage
from atlas.contract import ExecutionReceipt


def _row_origins(rows, prefix):
    return {
        "rows": [
            {key: frozenset({f"{prefix}.{index}.{key}"}) for key in row}
            for index, row in enumerate(rows)
        ]
    }


def _rows():
    return [
        {"name": "Arlene", "kind": "storm", "n": "1,836", "type": "TS"},
        {"name": "Dennis", "kind": "storm", "n": "2", "type": "HU"},
        {"name": "Other", "kind": "other", "n": "5", "type": "TS"},
    ]


def test_list_comprehensions_expand_to_the_lazy_map_filter_surface():
    assert expand_expression("[x['name'] for x in rows]") == "map(rows, 'x', x['name'])"
    assert (
        expand_expression("[num(x['n']) for x in rows if x['kind'] == 'storm']")
        == "map(filter(rows, 'x', x['kind'] == 'storm'), 'x', num(x['n']))"
    )


def test_list_comprehension_value_and_provenance_equal_the_lazy_form():
    rows = _rows()
    origins = _row_origins(rows, "season.output")
    comprehension = evaluate_with_provenance(
        "[num(x['n']) for x in rows if x['kind'] == 'storm']", {"rows": rows}, input_origins=origins
    )
    lazy = evaluate_with_provenance(
        "map(filter(rows, 'x', x['kind'] == 'storm'), 'x', num(x['n']))",
        {"rows": rows}, input_origins=origins,
    )
    assert comprehension.value == lazy.value == [1836, 2]
    assert comprehension.provenance == lazy.provenance == ["G", "G"]
    assert comprehension.origin_shape == lazy.origin_shape


def test_generator_expressions_in_aggregates_expand_to_the_same_lazy_lists():
    rows = _rows()
    origins = _row_origins(rows, "season.output")
    cases = [
        ("sum(num(x['n']) for x in rows)", "sum(map(rows, 'x', num(x['n'])))"),
        ("len([x['name'] for x in rows if x['kind'] == 'storm'])", "len(map(filter(rows, 'x', x['kind'] == 'storm'), 'x', x['name']))"),
        ("max(num(x['n']) for x in rows)", "max(map(rows, 'x', num(x['n'])))"),
        ("any(x['type'] == 'HU' for x in rows)", "any(map(rows, 'x', x['type'] == 'HU'))"),
        ("all(x['kind'] == 'storm' for x in rows)", "all(map(rows, 'x', x['kind'] == 'storm'))"),
        ("sorted(x['name'] for x in rows)", "sorted(map(rows, 'x', x['name']))"),
    ]
    for comprehension, lazy_form in cases:
        comp = evaluate_with_provenance(comprehension, {"rows": rows}, input_origins=origins)
        lazy = evaluate_with_provenance(lazy_form, {"rows": rows}, input_origins=origins)
        assert comp.value == lazy.value
        assert comp.provenance == lazy.provenance
        assert comp.origin_shape == lazy.origin_shape


def test_dict_comprehension_uses_dict_by_and_tracks_per_element_provenance():
    rows = _rows()
    origins = _row_origins(rows, "season.output")
    expression = "{x['type']: x['name'] for x in rows if x['kind'] == 'storm'}"
    assert expand_expression(expression) == (
        "dict_by(filter(rows, 'x', x['kind'] == 'storm'), 'x', x['type'], x['name'])"
    )
    analysis = evaluate_with_provenance(expression, {"rows": rows}, input_origins=origins)
    direct = evaluate_with_provenance(
        "dict_by(filter(rows, 'x', x['kind'] == 'storm'), 'x', x['type'], x['name'])",
        {"rows": rows}, input_origins=origins,
    )
    assert analysis.value == {"TS": "Arlene", "HU": "Dennis"}
    assert analysis.value == direct.value
    assert analysis.provenance == direct.provenance == {"TS": "G", "HU": "G"}
    assert analysis.origin_shape == direct.origin_shape


def test_dict_comprehension_refuses_duplicate_keys():
    rows = [
        {"type": "same", "name": "first"},
        {"type": "same", "name": "second"},
    ]
    with pytest.raises(ComputeError, match="duplicate key"):
        evaluate("{x['type']: x['name'] for x in rows}", {"rows": rows})
    with pytest.raises(ComputeError, match="duplicate key"):
        evaluate("dict_by(rows, 'x', x['type'], x['name'])", {"rows": rows})


def test_fabricated_literals_inside_comprehension_templates_stay_ungrounded():
    rows = _rows()
    origins = _row_origins(rows, "season.output")
    fabricated_list = evaluate_with_provenance(
        "['invented-result' for x in rows]", {"rows": rows}, input_origins=origins
    )
    assert fabricated_list.value == ["invented-result"] * 3
    assert fabricated_list.provenance == ["C", "C", "C"]

    fabricated_dict_value = evaluate_with_provenance(
        "{x['type']: 'invented-result' for x in rows if x['kind'] == 'storm'}",
        {"rows": rows}, input_origins=origins,
    )
    assert fabricated_dict_value.value == {"TS": "invented-result", "HU": "invented-result"}
    assert set(fabricated_dict_value.provenance.values()) == {"U"}

    fabricated_dict_key = evaluate_with_provenance(
        "{'invented-key': x['name'] for x in rows if x['type'] == 'HU'}",
        {"rows": rows}, input_origins=origins,
    )
    assert set(fabricated_dict_key.provenance.values()) == {"U"}


def test_rejected_comprehension_forms_have_helpful_errors():
    rows = _rows()
    with pytest.raises(ComputeError, match="single-generator"):
        evaluate("[x for x in rows for y in rows]", {"rows": rows})
    with pytest.raises(ComputeError, match="Nested comprehensions"):
        evaluate("[[y for y in x['values']] for x in rows]", {"rows": rows})
    with pytest.raises(ComputeError, match="tuple targets"):
        evaluate("[a for a, b in zip(rows, rows)]", {"rows": rows})
    with pytest.raises(ComputeError, match="walrus"):
        evaluate("[(y := x['n']) for x in rows]", {"rows": rows})


def _receipt(spec, output):
    return ExecutionReceipt(
        task_id=spec.id,
        site=spec.site or "",
        task_kind=spec.task_kind,
        effect_class=spec.effect_class,
        status="ok",
        verified=True,
        output=output,
        output_type="records",
        final_url=spec.start_url,
        final_text=str(output),
        evidence={"requests": [{"method": "GET", "url": spec.start_url or ""}]},
        errors=[],
    )


def _planner(plan):
    def complete(*_args, **_kwargs):
        return {"json": plan, "text": "", "usd": 0, "latency_s": 0}
    return complete


def test_finish_refuses_a_comprehension_that_injects_fabricated_values():
    rows = [{"name": "Arlene"}, {"name": "Dennis"}]
    plan = {"actions": [
        {"type": "run_step", "id": "read", "task": "read storm rows", "site": "one.test", "start_url": "http://one.test/"},
        {"type": "compute", "id": "calc", "expression": "{'names': ['fabricated-name' for x in rows]}",
         "inputs": {"rows": "@read.output"}, "depends_on": ["read"]},
        {"type": "finish", "id": "done", "result": "@calc.output", "depends_on": ["calc"], "sources": ["read", "calc"]},
    ]}
    result = triage(
        "Return storm names.",
        complete=_planner(plan),
        solve_step=lambda spec, _memory, **_kwargs: _receipt(spec, rows),
        max_turns=2,
    )
    assert result.status != "completed"
    assert any(trace["action_id"] == "calc" for trace in result.traces)


def test_finish_accepts_a_grounded_comprehension_over_verified_rows():
    rows = [{"name": "Arlene", "n": "1,836", "type": "TS"}, {"name": "Dennis", "n": "2", "type": "HU"}]
    plan = {"actions": [
        {"type": "run_step", "id": "read", "task": "read storm rows", "site": "one.test", "start_url": "http://one.test/"},
        {"type": "compute", "id": "calc", "expression": (
            "{'total': sum(num(x['n']) for x in rows), "
            "'names': [x['name'] for x in rows], "
            "'by_type': {x['type']: x['name'] for x in rows}}"
        ), "inputs": {"rows": "@read.output"}, "depends_on": ["read"]},
        {"type": "finish", "id": "done", "result": "@calc.output", "depends_on": ["calc"], "sources": ["read", "calc"]},
    ]}
    result = triage(
        "Return total damage, storm names, and storm names by type.",
        complete=_planner(plan),
        solve_step=lambda spec, _memory, **_kwargs: _receipt(spec, rows),
        max_turns=2,
    )
    assert result.status == "completed"
    assert result.result == {"total": 1838, "names": ["Arlene", "Dennis"], "by_type": {"TS": "Arlene", "HU": "Dennis"}}


def test_anchored_three_variable_width_regex_segments_are_accepted():
    assert evaluate(
        r"re_extract(text, r'^([A-Za-z]+):(\d+):(\w+)', 3)",
        {"text": "Count:42:xYz"},
    ) == "xYz"


def test_planner_prompt_documents_single_generator_comprehensions_and_dict_by():
    assert "single-generator comprehensions" in PLANNER_SYSTEM
    assert "dict_by" in PLANNER_SYSTEM
    assert "do NOT use list comprehensions" not in PLANNER_SYSTEM
