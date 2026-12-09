import pytest

from atlas.compass.compute import ComputeError, evaluate, evaluate_with_provenance, expand_expression
from atlas.compass.engine import triage
from atlas.contract import ExecutionReceipt


def _row_origins(rows, prefix):
    return {
        "rows": [
            {key: frozenset({f"{prefix}.{index}.{key}"}) for key in row}
            for index, row in enumerate(rows)
        ]
    }


def test_num_parses_only_plain_numeric_looking_strings():
    assert evaluate("num(text)", {"text": "1,836"}) == 1836
    assert evaluate("num(text)", {"text": "1,836.25"}) == 1836.25
    assert evaluate("num(text)", {"text": "-42"}) == -42
    assert evaluate("num(text)", {"text": "42"}) == 42

    for text in ("$2.5 billion", "1,23", "1.2.3", "NaN", "two"):
        with pytest.raises(ComputeError, match="cannot parse non-numeric text"):
            evaluate("num(text)", {"text": text})

    with pytest.raises(ComputeError, match=r"sum\(\) accepts only numeric operands"):
        evaluate("sum(values)", {"values": ["1,836"]})


def test_map_sum_filter_and_count_by_are_lazy_and_bounded():
    rows = [{"index": index, "kind": "even" if index % 2 == 0 else "odd"} for index in range(600)]
    expression = "map(rows, 'x', x['index'])"
    assert evaluate(expression, {"rows": rows}) == list(range(600))
    assert evaluate("sum_by(rows, 'x', x['index'])", {"rows": rows}) == sum(range(600))
    assert len(evaluate("filter(rows, 'x', x['index'] % 2 == 0)", {"rows": rows})) == 300
    assert evaluate("count_by(rows, 'x', x['kind'])", {"rows": rows}) == {"even": 300, "odd": 300}

    too_many = [0] * 5001
    with pytest.raises(ComputeError, match="collection exceeds safety size limit"):
        evaluate("map(rows, 'x', x)", {"rows": too_many})


def test_imap_len_rows_routes_to_lazy_map_without_macro_expansion():
    rows = [{"n": "1,836"}, {"n": "2"}]
    expression = "imap(rows, len(rows), 'x', num(x['n']))"
    assert expand_expression(expression) == "map(rows, 'x', num(x['n']))"
    assert evaluate(expression, {"rows": rows}) == [1836, 2]

    large = [{"n": "1"}] * 501
    assert evaluate(expression, {"rows": large}) == [1] * 501

    assert expand_expression("imap(rows, 2, 'x', num(x['n']))") == "[num(rows[0]['n']), num(rows[1]['n'])]"
    with pytest.raises(Exception, match="exceeds safety size limit"):
        evaluate("imap(rows, 501, 'x', x)", {"rows": rows})


def test_m2_style_numeric_string_aggregation_is_grounded():
    rows = [
        {"storm_number": 1, "name": "Arlene", "type": "TS", "winds_kt": 60, "pressure_mb": 989,
         "direct_deaths_text": "1", "us_damage_million_text": "0"},
        {"storm_number": 4, "name": "Dennis", "type": "HU", "winds_kt": 130, "pressure_mb": 930,
         "direct_deaths_text": "42", "us_damage_million_text": "2,545"},
        {"storm_number": 5, "name": "Emily", "type": "MH", "winds_kt": 140, "pressure_mb": 929,
         "direct_deaths_text": "6", "us_damage_million_text": "125,000"},
    ]
    origins = _row_origins(rows, "season.output")
    expression = (
        "{'strongest_storm': first(sorted(rows, key='winds_kt', reverse=True))['name'], "
        "'lowest_pressure_storm': first(sorted(rows, key='pressure_mb'))['name'], "
        "'direct_deaths_total': sum_by(rows, 'x', num(x['direct_deaths_text'])), "
        "'us_damage_million_total': sum_by(rows, 'x', num(x['us_damage_million_text'])), "
        "'mh_count': count_by(rows, 'x', x['type'])['MH'], "
        "'top_three_wind_storms': map(sorted(rows, key='winds_kt', reverse=True), 'x', x['name'])}"
    )
    analysis = evaluate_with_provenance(expression, {"rows": rows}, input_origins=origins)
    assert analysis.value["strongest_storm"] == "Emily"
    assert analysis.value["lowest_pressure_storm"] == "Emily"
    assert analysis.value["direct_deaths_total"] == 49
    assert analysis.value["us_damage_million_total"] == 127545
    assert analysis.value["mh_count"] == 1
    assert analysis.value["top_three_wind_storms"] == ["Emily", "Dennis", "Arlene"]
    assert analysis.provenance == {
        "strongest_storm": "G",
        "lowest_pressure_storm": "G",
        "direct_deaths_total": "G",
        "us_damage_million_total": "G",
        "mh_count": "G",
        "top_three_wind_storms": ["G", "G", "G"],
    }


def test_l1_style_runtime_sized_type_sequences_and_counts_are_grounded():
    rows = [
        {"catalog_number": 1, "date": "2024 Jan 01", "type": "Total"},
        {"catalog_number": 2, "date": "2024 Feb 01", "type": "Partial"},
        {"catalog_number": 3, "date": "2025 Mar 01", "type": "Annular"},
    ]
    origins = _row_origins(rows, "solar.output")
    expression = (
        "{'solar_row_count': len(rows), "
        "'solar_rows_in_2024': len(filter(rows, 'x', startswith(x['date'], '2024'))), "
        "'solar_total_count': count_by(rows, 'x', x['type'])['Total'], "
        "'solar_2024_types_chronological': map(filter(rows, 'x', startswith(x['date'], '2024')), 'x', x['type'])}"
    )
    analysis = evaluate_with_provenance(
        expression,
        {"rows": rows},
        input_origins=origins,
        goal_text="Use full labels Partial, Annular, Total, Hybrid, and Penumbral in string/list outputs.",
    )
    assert analysis.value == {
        "solar_row_count": 3,
        "solar_rows_in_2024": 2,
        "solar_total_count": 1,
        "solar_2024_types_chronological": ["Total", "Partial"],
    }
    assert analysis.provenance == {
        "solar_row_count": "G",
        "solar_rows_in_2024": "G",
        "solar_total_count": "G",
        "solar_2024_types_chronological": ["G", "G"],
    }


def test_map_provenance_matches_the_unrolled_elementwise_expression():
    rows = [{"n": "1,836", "kind": "storm"}, {"n": "2", "kind": "storm"}]
    origins = _row_origins(rows, "season.output")
    lazy = evaluate_with_provenance("map(rows, 'x', num(x['n']))", {"rows": rows}, input_origins=origins)
    unrolled = evaluate_with_provenance("[num(rows[0]['n']), num(rows[1]['n'])]", {"rows": rows}, input_origins=origins)
    assert lazy.value == unrolled.value == [1836, 2]
    assert lazy.provenance == unrolled.provenance == ["G", "G"]
    assert lazy.origin_shape == unrolled.origin_shape


def test_num_keeps_provenance_and_literal_template_values_do_not():
    rows = [{"n": "1,836"}, {"n": "2"}]
    origins = _row_origins(rows, "season.output")
    converted = evaluate_with_provenance("map(rows, 'x', num(x['n']))", {"rows": rows}, input_origins=origins)
    assert converted.provenance == ["G", "G"]

    fabricated = evaluate_with_provenance("map(rows, 'x', 'invented-result')", {"rows": rows}, input_origins=origins)
    assert fabricated.value == ["invented-result", "invented-result"]
    assert fabricated.provenance == ["C", "C"]

    fabricated_sum = evaluate_with_provenance("sum_by(rows, 'x', 42)", {"rows": rows}, input_origins=origins)
    assert fabricated_sum.value == 84
    assert fabricated_sum.provenance == "C"
    fabricated_count = evaluate_with_provenance("count_by(rows, 'x', 'invented-key')", {"rows": rows}, input_origins=origins)
    assert fabricated_count.value == {"invented-key": 2}
    assert fabricated_count.provenance == {"invented-key": "C"}


def test_swapped_contestant_label_binding_is_still_refused():
    goal = "Which of 'Alpha' or 'Beta' is larger?"
    inputs = {"left": 2, "right": 1}
    origins = {"left": frozenset({"left.output.n"}), "right": frozenset({"right.output.n"})}

    def binding(swapped=False):
        expected = {
            "Alpha": {"right.output.n" if swapped else "left.output.n"},
            "Beta": {"left.output.n" if swapped else "right.output.n"},
        }
        return lambda paths, label, _peer, _contestants: set(paths) == expected.get(label, set())

    legitimate = evaluate_with_provenance(
        "'Alpha' if left > right else 'Beta'",
        inputs,
        input_origins=origins,
        goal_text=goal,
        label_binding=binding(),
    )
    assert legitimate.provenance == "G"

    swapped = evaluate_with_provenance(
        "'Alpha' if left > right else 'Beta'",
        inputs,
        input_origins=origins,
        goal_text=goal,
        label_binding=binding(swapped=True),
    )
    assert swapped.provenance == "U"


def _receipt(spec, output):
    return ExecutionReceipt(
        task_id=spec.id,
        site=spec.site or "",
        task_kind=spec.task_kind,
        effect_class=spec.effect_class,
        status="ok",
        verified=True,
        output=output,
        output_type="records" if isinstance(output, list) else "dict",
        final_url=spec.start_url,
        final_text=str(output),
        evidence={"requests": [{"method": "GET", "url": spec.start_url or ""}]},
        errors=[],
    )


def _planner(plan):
    def complete(*_args, **_kwargs):
        return {"json": plan, "text": "", "usd": 0, "latency_s": 0}
    return complete


def test_finish_refuses_a_lazy_map_that_injects_fabricated_values():
    rows = [{"name": "Arlene"}, {"name": "Dennis"}]
    plan = {"actions": [
        {"type": "run_step", "id": "read", "task": "read storm rows", "site": "one.test", "start_url": "http://one.test/"},
        {"type": "compute", "id": "calc", "expression": "{'names': map(rows, 'x', 'fabricated-name')}",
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


def test_finish_accepts_a_lazy_map_over_verified_rows():
    rows = [{"name": "Arlene", "n": "1,836"}, {"name": "Dennis", "n": "2"}]
    plan = {"actions": [
        {"type": "run_step", "id": "read", "task": "read storm rows", "site": "one.test", "start_url": "http://one.test/"},
        {"type": "compute", "id": "calc", "expression": "{'total': sum_by(rows, 'x', num(x['n'])), 'names': map(rows, 'x', x['name'])}",
         "inputs": {"rows": "@read.output"}, "depends_on": ["read"]},
        {"type": "finish", "id": "done", "result": "@calc.output", "depends_on": ["calc"], "sources": ["read", "calc"]},
    ]}
    result = triage(
        "Return total damage and storm names.",
        complete=_planner(plan),
        solve_step=lambda spec, _memory, **_kwargs: _receipt(spec, rows),
        max_turns=2,
    )
    assert result.status == "completed"
    assert result.result == {"total": 1838, "names": ["Arlene", "Dennis"]}


def _offline_replay_engine(jsonl_name, task_prefix):
    """Replay verified leaf receipts from a recorded run through the current engine, with no network/model use."""
    from pathlib import Path
    import json
    from atlas.compass import engine as compass_engine

    atlas_dir = Path(__file__).resolve().parents[1]
    rows = [json.loads(line) for line in open(atlas_dir / jsonl_name, encoding="utf-8")]
    row = next(
        item for item in rows
        if item.get("task_id", "").startswith(task_prefix) and "run_output" in item and item.get("pass_index", 0) == 0
    )
    suite = json.load(open(atlas_dir / "eval/compass_heldout_v6/compass_heldout_v6.json", encoding="utf-8"))
    goal = next(task["goal"] for task in suite["tasks"] if task["id"] == row["task_id"])
    eng = compass_engine.CompassEngine()
    eng._goal_text = goal
    for trace in row["run_output"]["traces"]:
        if trace["action_type"] == "run_step" and trace["status"] == "ok":
            receipt = trace["receipt"]
            eng.receipts.append(receipt)
            eng.values[trace["action_id"]] = {
                "status": "ok", "grounded": True, "receipt_origin": trace["action_id"], "output": receipt["output"],
            }
            action = compass_engine.CompassAction(**{
                key: value for key, value in trace["action"].items()
                if key in compass_engine.CompassAction.__dataclass_fields__
            })
            eng._record_value_trace(action, status="ok", output=receipt["output"], receipt=receipt, grounded=True)
    return eng


def _execute_replayed_compute(eng, action_id, expression, inputs, depends_on):
    from atlas.compass import engine as compass_engine

    action = compass_engine.CompassAction(
        type="compute", id=action_id, expression=expression, inputs=inputs, depends_on=depends_on,
    )
    eng._execute_non_run(action, compass_engine.BudgetTracker(compass_engine.Budgets()))
    return eng.values[action_id]


def test_offline_replay_m2_leaf_rows_with_rewritten_lazy_compute_are_grounded():
    eng = _offline_replay_engine("eval/results/v6_blind_20261209/compass.jsonl", "M2_")
    value = _execute_replayed_compute(
        eng,
        "lazy-m2",
        "{'direct_deaths_total': sum_by(losses, 'x', num(x['direct_deaths_text'])), "
        "'us_damage_million_total': sum_by(losses, 'x', num(x['us_damage_million_text'])), "
        "'type_counts': count_by(storms, 'x', x['type']), "
        "'ranked_names': map(sorted(sorted(storms, key='storm_number'), key='winds_kt', reverse=True), 'x', x['name'])}",
        {"storms": "@storm-rows.output", "losses": "@storm-loss-records.output"},
        ["storm-rows", "storm-loss-records"],
    )
    assert value["status"] == "ok"
    assert value["grounded"] is True
    losses = eng.values["storm-loss-records"]["output"]
    storms = eng.values["storm-rows"]["output"]
    assert value["output"]["direct_deaths_total"] == sum(int(row["direct_deaths_text"].replace(",", "")) for row in losses)
    assert value["output"]["us_damage_million_total"] == sum(int(row["us_damage_million_text"].replace(",", "")) for row in losses)
    assert len(value["output"]["ranked_names"]) == len(storms) == 31
    assert sum(value["output"]["type_counts"].values()) == len(storms)


def test_offline_replay_l1_leaf_rows_with_rewritten_lazy_compute_are_grounded():
    eng = _offline_replay_engine("eval/results/v6_ab_20261209/tipsol/compass.jsonl", "L1_")
    value = _execute_replayed_compute(
        eng,
        "lazy-l1",
        "{'solar_row_count': len(solar), 'lunar_row_count': len(lunar), "
        "'combined_row_count': len(solar) + len(lunar), "
        "'absolute_row_count_difference': abs(len(solar) - len(lunar)), "
        "'solar_type_counts': count_by(solar, 'x', x['type_code']), "
        "'lunar_type_counts': count_by(lunar, 'x', x['type_code']), "
        "'solar_2024_type_codes': map(filter(solar, 'x', x['year'] == 2024), 'x', x['type_code']), "
        "'lunar_2024_type_codes': map(filter(lunar, 'x', x['year'] == 2024), 'x', x['type_code'])}",
        {"solar": "@solar.output", "lunar": "@lunar.output"},
        ["solar", "lunar"],
    )
    assert value["status"] == "ok"
    assert value["grounded"] is True
    assert value["output"]["solar_row_count"] == 224
    assert value["output"]["lunar_row_count"] == 228
    assert value["output"]["combined_row_count"] == 452
    assert value["output"]["absolute_row_count_difference"] == 4
    assert len(value["output"]["solar_2024_type_codes"]) == 2
    assert len(value["output"]["lunar_2024_type_codes"]) == 2
