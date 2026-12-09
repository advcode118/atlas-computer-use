"""Original-goal membership constraints and evidence-backed code-label normalization."""

from atlas import scriptgen
from atlas.contract import StepSpec
from atlas.compass import compute
from atlas.compass.engine import Budgets, BudgetTracker, CompassAction, CompassEngine


def _seed_leaf(eng, action_id, output, *, final_text="", url="http://evidence.test/"):
    receipt = {"task_id": action_id, "ok": True, "verified": True, "output": output,
               "final_url": url, "final_text": final_text,
               "evidence": {"requests": [{"method": "GET", "url": url}]}}
    eng.receipts.append(receipt)
    action = CompassAction(type="run_step", id=action_id, task="extract evidence", start_url=url)
    eng._record_value_trace(action, status="ok", output=output, receipt=receipt, grounded=True)


def _normalization_engine(rows=None, final_text=None):
    eng = CompassEngine()
    eng._goal_text = "Use the labels Partial, Annular, Total, and Hybrid in the answer."
    rows = rows if rows is not None else [{"type": "T"}]
    if final_text is None:
        final_text = "Partial\tP\t77\nAnnular\tA\t72\nTotal\tT\t68\nHybrid\tH\t7"
    _seed_leaf(eng, "catalog", rows, final_text=final_text)
    return eng


def _normalization_provenance(eng, expression):
    action = CompassAction(type="compute", id="normalize", expression=expression,
                           inputs={"rows": "@catalog.output"})
    resolved = eng._resolve_refs(action.inputs)
    value = compute.evaluate(expression, resolved)
    return value, eng._compute_provenance(action, resolved, output_value=value)


def test_evidence_backed_injective_code_label_normalization_is_grounded():
    eng = _normalization_engine()
    expr = "{'P':'Partial','A':'Annular','T':'Total','H':'Hybrid'}[rows[0]['type']]"
    value, (provenance, origin_shape) = _normalization_provenance(eng, expr)
    assert value == "Total"
    assert provenance == "G"
    assert origin_shape == frozenset({"catalog.0.type"})


def test_adversarially_swapped_or_noninjective_code_label_maps_are_refused():
    eng = _normalization_engine()
    swapped = "{'P':'Total','A':'Annular','T':'Partial','H':'Hybrid'}[rows[0]['type']]"
    value, (provenance, origin_shape) = _normalization_provenance(eng, swapped)
    assert value == "Partial"
    assert provenance == "U"
    assert origin_shape is None

    noninjective = "{'P':'Partial','A':'Partial','T':'Total','H':'Hybrid'}[rows[0]['type']]"
    value, (provenance, origin_shape) = _normalization_provenance(eng, noninjective)
    assert value == "Total"
    assert provenance == "U"
    assert origin_shape is None


def test_label_normalization_requires_pairing_not_mere_prose_cooccurrence():
    eng = _normalization_engine(final_text="The catalog discusses P, A, T, H, Partial, Annular, Total and Hybrid.")
    expr = "{'P':'Partial','A':'Annular','T':'Total','H':'Hybrid'}[rows[0]['type']]"
    value, (provenance, origin_shape) = _normalization_provenance(eng, expr)
    assert value == "Total"
    assert provenance == "U"
    assert origin_shape is None


def test_normalization_finish_completes_when_pairs_are_page_evidence():
    eng = _normalization_engine()
    expr = "{'P':'Partial','A':'Annular','T':'Total','H':'Hybrid'}[rows[0]['type']]"
    calc = CompassAction(type="compute", id="calc", expression=expr, inputs={"rows": "@catalog.output"})
    eng._execute_non_run(calc, BudgetTracker(Budgets()))
    assert eng.values["calc"]["status"] == "ok"
    finish = CompassAction(type="finish", id="finish", result={"target_type": "@calc.output"}, sources=["catalog", "calc"])
    result = eng._execute_terminal(finish, allow_finish_repair=False)
    assert result.status == "completed"
    assert result.result == {"target_type": "Total"}


def _membership_engine(rows):
    eng = CompassEngine()
    eng._goal_text = "Open the airport page and count runway lengths. Return JSON key runway_count."
    _seed_leaf(eng, "airport", rows)
    return eng


def _membership_finish(eng, expression):
    calc = CompassAction(type="compute", id="calc", expression=expression, inputs={"rows": "@airport.output"})
    eng._execute_non_run(calc, BudgetTracker(Budgets()))
    assert eng.values["calc"]["status"] == "ok"
    finish = CompassAction(type="finish", id="finish", result="@calc.output", sources=["airport", "calc"])
    return eng._execute_terminal(finish, allow_finish_repair=False)


def test_wrong_category_collection_row_in_unfiltered_aggregate_is_refused():
    eng = _membership_engine([
        {"heading": "Runway 10L/28R", "dimensions_text": "13000 x 150 ft"},
        {"heading": "Helipad H1", "dimensions_text": "200 x 100 ft"},
    ])
    result = _membership_finish(eng, "{'runway_count': len(rows)}")
    assert result.status == "abstained"
    assert "wrong-category collection row" in result.reason
    assert "airport.1" in result.reason


def test_explicit_compute_membership_filter_keeps_correct_answer_completable():
    eng = _membership_engine([
        {"heading": "Runway 10L/28R", "dimensions_text": "13000 x 150 ft"},
        {"heading": "Helipad H1", "dimensions_text": "200 x 100 ft"},
    ])
    result = _membership_finish(eng, "{'runway_count': len(where(rows, 'heading', 'startswith', 'Runway'))}")
    assert result.status == "completed"
    assert result.result == {"runway_count": 1}


def test_runway_only_collection_recall_is_not_refused():
    eng = _membership_engine([
        {"heading": "Runway 10L/28R", "dimensions_text": "13000 x 150 ft"},
        {"heading": "Runway 9R/27L", "dimensions_text": "11260 x 150 ft"},
    ])
    result = _membership_finish(eng, "{'runway_count': len(rows)}")
    assert result.status == "completed"
    assert result.result == {"runway_count": 2}


def test_run_step_spec_carries_original_goal_and_verifier_prompt_shows_membership_constraints():
    goal = "Compare runway counts. Only runways count; exclude helipads."
    eng = CompassEngine()
    eng._goal_text = goal
    action = CompassAction(type="run_step", id="leaf", task="Extract every Runway Information subsection",
                           site="example.test", start_url="http://example.test/")
    spec, error = eng._prepare_run_spec(action)
    assert error is None
    assert spec.original_goal == goal

    verifier_input = scriptgen.build_verifier_input(spec.to_task_dict(),
        {"final_text": "Runway 10L/28R\nHelipad H1", "answer": []}, spec)
    assert "Original user goal" in verifier_input
    assert goal in verifier_input
    assert "wrong-category items" in verifier_input


def test_original_goal_round_trips_only_when_present():
    spec = StepSpec.from_task({"task": "read", "original_goal": "parent goal"})
    assert spec.to_task_dict()["original_goal"] == "parent goal"
    plain = StepSpec.from_task({"task": "read"})
    assert "original_goal" not in plain.to_task_dict()


def test_adjacent_rows_across_newlines_do_not_validate_a_swapped_pair():
    eng = _normalization_engine(final_text="Partial P\nTotal T\nAnnular A\nHybrid H")
    swapped = "{'P':'Total','A':'Annular','T':'Partial','H':'Hybrid'}[rows[0]['type']]"
    value, (provenance, origin_shape) = _normalization_provenance(eng, swapped)
    assert value == "Partial"
    assert provenance == "U"
    assert origin_shape is None


def test_normalization_relaxation_does_not_cover_an_arbitrary_default_label():
    eng = _normalization_engine()
    expr = "{'P':'Partial','A':'Annular','T':'Total','H':'Hybrid'}.get(rows[0]['type'], 'Total')"
    value, (provenance, origin_shape) = _normalization_provenance(eng, expr)
    assert value == "Total"
    assert provenance == "U"
    assert origin_shape is None
