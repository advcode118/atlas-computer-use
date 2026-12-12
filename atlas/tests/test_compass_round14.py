"""Offline regressions for round-14 compass engine findings."""

from atlas.contract import ExecutionReceipt, infer_output_type
from atlas.compass import triage


def receipt(spec, output):
    return ExecutionReceipt(
        task_id=spec.id,
        site=spec.site or "",
        task_kind=spec.task_kind,
        effect_class=spec.effect_class,
        status="ok",
        verified=True,
        output=output,
        output_type=infer_output_type(output),
        final_url=spec.start_url,
        final_text=str(output),
        session_id=spec.session_id,
        errors=[],
    )


def planner(plan):
    def complete(model, system, prompt, json_schema=None, timeout_s=180):
        return {"json": plan, "text": "", "usd": 0.0, "latency_s": 0.0, "attempts": 1}
    return complete


def leaf(action_id, task="read the page", slug="page"):
    return {
        "type": "run_step",
        "id": action_id,
        "task": task,
        "site": "one.test",
        "start_url": f"http://one.test/{slug}",
    }


def compute(action_id, expression, inputs, depends_on):
    return {
        "type": "compute",
        "id": action_id,
        "expression": expression,
        "inputs": inputs,
        "depends_on": list(depends_on),
    }


def finish(result, sources):
    return {
        "type": "finish",
        "id": "done",
        "result": result,
        "sources": list(sources),
        "depends_on": list(sources),
    }


def run_plan(plan, outputs, goal):
    def solve(spec, model, **kwargs):
        return receipt(spec, outputs[spec.id])
    return triage(goal, complete=planner(plan), solve_step=solve, plan_reuse=False)


def price_comparison_plan(expression):
    return {"actions": [
        leaf("alpha", "read Alpha", "alpha"),
        leaf("beta", "read Beta", "beta"),
        compute("winner", expression,
                {"a": "@alpha.output.price", "b": "@beta.output.price"}, ["alpha", "beta"]),
        finish({"winner": "@winner.output"}, ["winner"]),
    ]}


def run_price_comparison(expression, goal):
    return run_plan(price_comparison_plan(expression), {
        "alpha": {"name": "Alpha", "price": 9},
        "beta": {"name": "Beta", "price": 2},
    }, goal)


def test_r14_more_affordable_uses_min_price_direction():
    result = run_price_comparison(
        '"Alpha" if a < b else "Beta"',
        "compare Alpha and Beta and determine which is more affordable",
    )
    assert result.status == "completed", result.reason
    assert result.result == {"winner": "Beta"}


def test_r14_more_expensive_uses_max_price_direction():
    result = run_price_comparison(
        '"Alpha" if a > b else "Beta"',
        "compare Alpha and Beta and determine which is more expensive",
    )
    assert result.status == "completed", result.reason
    assert result.result == {"winner": "Alpha"}


def test_r14_affordable_comparison_in_the_wrong_direction_is_refused():
    result = run_price_comparison(
        '"Alpha" if a > b else "Beta"',
        "compare Alpha and Beta and determine which is more affordable",
    )
    assert result.status == "abstained"
    assert "literal or ungrounded" in (result.reason or "")


def test_r14_more_x_uses_max_direction():
    plan = {"actions": [
        leaf("alpha", "read Alpha", "alpha"),
        leaf("beta", "read Beta", "beta"),
        compute("winner", '"Alpha" if a > b else "Beta"',
                {"a": "@alpha.output.pages", "b": "@beta.output.pages"}, ["alpha", "beta"]),
        finish({"winner": "@winner.output"}, ["winner"]),
    ]}
    result = run_plan(plan, {
        "alpha": {"name": "Alpha", "pages": 9},
        "beta": {"name": "Beta", "pages": 2},
    }, "compare Alpha and Beta and determine which has more pages")
    assert result.status == "completed", result.reason
    assert result.result == {"winner": "Alpha"}


def test_r14_unknown_comparative_phrase_abstains_instead_of_guessing_direction():
    result = run_price_comparison(
        '"Alpha" if a > b else "Beta"',
        "compare Alpha and Beta and determine which is preferable",
    )
    assert result.status == "abstained"
    assert "literal or ungrounded" in (result.reason or "")


def test_r14_formatting_wrapper_preserves_originating_receipt_subject():
    plan = {"actions": [
        leaf("read", "read the main product", "product"),
        compute("wrapped", '{"details": {"price": x}}', {"x": "@read.output.price"}, ["read"]),
        finish({"price": "@wrapped.output.details.price"}, ["wrapped"]),
    ]}
    result = run_plan(plan, {"read": {"price": 9}},
                      "read the main product. Return JSON with keys: price (number).")
    assert result.status == "completed", result.reason
    assert result.result == {"price": 9}


def test_r14_related_receipt_subject_still_fails_through_formatting_wrapper():
    plan = {"actions": [
        leaf("read", "read the main product", "product"),
        compute("wrapped", '{"details": {"price": x}}', {"x": "@read.output.related.price"}, ["read"]),
        finish({"price": "@wrapped.output.details.price"}, ["wrapped"]),
    ]}
    result = run_plan(plan, {"read": {"related": {"price": 3}}},
                      "read the main product. Return JSON with keys: price (number).")
    assert result.status == "abstained"
    assert "subject container" in (result.reason or "")


def test_r14_absence_for_goal_target_completes():
    plan = {"actions": [
        leaf("search-a", "search for A", "search-a"),
        finish({"exists": False}, ["search-a"]),
    ]}
    result = run_plan(plan, {"search-a": []},
                      'Does "A" exist? Return JSON with keys: exists (boolean).')
    assert result.status == "completed", result.reason
    assert result.result == {"exists": False}


def test_r14_other_entity_identity_cannot_authorize_absence_for_goal_target():
    plan = {"actions": [
        leaf("positive-b", "read B", "b"),
        leaf("search-b", "search for B", "search-b"),
        finish({"exists": False}, ["positive-b", "search-b"]),
    ]}
    result = run_plan(plan, {
        "positive-b": {"title": "B", "price": 3},
        "search-b": [],
    }, 'Does "A" exist? Return JSON with keys: exists (boolean).')
    assert result.status == "abstained"
    assert "literal or ungrounded" in (result.reason or "")


def test_r14_category_proper_noun_cannot_authorize_absence_of_quoted_target():
    plan = {"actions": [
        leaf("search-category", "search the Mystery category", "mystery"),
        finish({"exists": False}, ["search-category"]),
    ]}
    result = run_plan(plan, {"search-category": []},
                      'Check the Mystery category for "Quantum Chronodynamics". Return JSON with keys: exists (boolean).')
    assert result.status == "abstained"
    assert "literal or ungrounded" in (result.reason or "")
