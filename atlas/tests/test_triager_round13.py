"""Offline regressions for round-13 triager engine findings."""

import pytest

from atlas import providers
from atlas.contract import ExecutionReceipt, StepSpec, infer_output_type
from atlas.triager import triage
from atlas.triager.engine import TriagerEngine
from atlas.triager.safety import classify_effect, external_commit_intent


def receipt(spec, output=None, *, status="ok", verified=True, errors=None):
    return ExecutionReceipt(
        task_id=spec.id,
        site=spec.site or "",
        task_kind=spec.task_kind,
        effect_class=spec.effect_class,
        status=status,
        verified=verified,
        output=output if status == "ok" else None,
        output_type=infer_output_type(output if status == "ok" else None),
        final_url=spec.start_url,
        final_text=str(output) if output is not None else "",
        session_id=spec.session_id,
        errors=list(errors or ([] if status == "ok" else ["leaf failed"])),
    )


def planner(responses):
    state = {"i": 0}

    def complete(model, system, prompt, json_schema=None, timeout_s=180):
        response = responses[min(state["i"], len(responses) - 1)] if isinstance(responses, list) else responses
        state["i"] += 1
        return {"json": response, "text": "", "usd": 0.0, "latency_s": 0.0, "attempts": 1}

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


def test_r13_ready_write_leaves_receive_their_own_admission_reservations():
    write_a = dict(leaf("write-a", "place order alpha", "a"), task_kind="mutate", effect_class="external_commit")
    write_b = dict(leaf("write-b", "place order beta", "b"), task_kind="mutate", effect_class="external_commit")
    plan = {"actions": [
        write_a,
        write_b,
        finish({"a": "@write-a.output", "b": "@write-b.output"}, ["write-a", "write-b"]),
    ]}
    seen = []

    def solve(spec, model, **kwargs):
        seen.append((spec.id, getattr(spec, "max_external_operations", None)))
        return receipt(spec, "done-" + spec.id)

    result = triage("place two independent orders", complete=planner(plan), solve_step=solve,
                    commit_approved=True, approved_commit_count=2, granted_hosts=["one.test"], plan_reuse=False)

    assert result.status == "completed", result.reason
    assert seen == [("write-a", 1), ("write-b", 1)]


def test_r13_automatic_mutation_reread_is_enforced_read_only_with_zero_writes():
    first = {"actions": [
        dict(leaf("mut", "set quantity to 2", "cart"), task_kind="mutate", effect_class="session_write", session="cart"),
    ]}
    stop = {"actions": [{"type": "abstain", "id": "stop", "result": None, "reason": "done testing"}]}
    seen = {}

    def solve(spec, model, **kwargs):
        if spec.id == "mut":
            return receipt(spec, status="failed", verified=False, errors=["write failed"])
        if "reread" in spec.id:
            seen["effect_class"] = spec.effect_class
            seen["max_external_operations"] = spec.max_external_operations
            return receipt(spec, {"state": "uncertain"})
        return receipt(spec, {"ok": True})

    result = triage("change the cart", complete=planner([first, stop]), solve_step=solve,
                    granted_hosts=["one.test"], plan_reuse=False)

    assert result.status == "abstained"
    assert seen == {"effect_class": "read_only", "max_external_operations": 0}


@pytest.mark.parametrize("text", [
    "Review the page (buy two tickets)",
    "(please submit)",
])
def test_r13_imperative_commit_inside_parentheses_is_detected(text):
    assert external_commit_intent(text) is not None
    assert classify_effect(text, "read_only") == "external_commit"


@pytest.mark.parametrize("text", [
    "submit the search (do not choose or purchase any item)",
    "(do not submit)",
])
def test_r13_negated_parenthetical_and_search_controls_are_not_commits(text):
    assert external_commit_intent(text) is None
    assert classify_effect(text, "read_only") == "read_only"


def test_r13_quoted_absence_goal_with_same_target_completes():
    plan = {"actions": [
        leaf("search", "search for Product B", "search"),
        finish({"exists": False}, ["search"]),
    ]}
    result = run_plan(plan, {"search": []},
                      'Does "Product B" exist? Return JSON with keys: exists (boolean).')
    assert result.status == "completed", result.reason
    assert result.result == {"exists": False}


@pytest.mark.parametrize("query,expected", [
    ("Product B", "completed"),
    ("Product A", "abstained"),
])
def test_r13_structured_absence_query_must_equal_the_same_target(query, expected):
    search_action = dict(leaf("search", "run catalog search", "search"), params={"q": query})
    plan = {"actions": [
        search_action,
        finish({"exists": False}, ["search"]),
    ]}
    result = run_plan(plan, {"search": {"query": query, "results": []}},
                      'Does "Product B" exist? Return JSON with keys: exists (boolean).')
    assert result.status == expected
    if expected == "completed":
        assert result.result == {"exists": False}
    else:
        assert "literal or ungrounded" in (result.reason or "")


def test_r13_absence_for_a_different_target_cannot_manufacture_false():
    plan = {"actions": [
        leaf("positive", "read Product A", "a"),
        leaf("search-b", "search for Product B", "search-b"),
        finish({"found": False}, ["positive", "search-b"]),
    ]}
    result = run_plan(plan, {
        "positive": {"title": "Product A", "price": 9},
        "search-b": [],
    }, "find Product A. Return JSON with keys: found (boolean).")
    assert result.status == "abstained"
    assert "literal or ungrounded" in (result.reason or "")


@pytest.mark.parametrize("literal", [None, False, 0])
def test_r13_planner_literal_compute_inputs_are_not_evidence(literal):
    plan = {"actions": [
        leaf("page", "read the item", "item"),
        compute("stock", "not x", {"x": literal}, ["page"]),
        finish({"in_stock": "@stock.output"}, ["stock"]),
    ]}
    result = run_plan(plan, {"page": {"note": "observed"}}, "is the item in stock?")
    assert result.status == "abstained"
    assert "literal or ungrounded" in (result.reason or "")


def test_r13_receipt_origin_false_input_remains_valid_compute_evidence():
    plan = {"actions": [
        leaf("page", "read the item", "item"),
        compute("stock", "not x", {"x": "@page.output.stock"}, ["page"]),
        finish({"in_stock": "@stock.output"}, ["stock"]),
    ]}
    result = run_plan(plan, {"page": {"stock": False}}, "is the item in stock?")
    assert result.status == "completed", result.reason
    assert result.result == {"in_stock": True}


def one_leaf_winner_plan(expression):
    return {"actions": [
        leaf("rows", "read Alpha and Beta rows", "rows"),
        compute("winner", expression,
                {"a": "@rows.output.0.price", "b": "@rows.output.1.price"}, ["rows"]),
        finish({"winner": "@winner.output"}, ["winner"]),
    ]}


def run_one_leaf_winner(expression, goal="compare Alpha and Beta and determine which is more expensive"):
    return run_plan(one_leaf_winner_plan(expression), {
        "rows": [{"name": "Alpha", "price": 9}, {"name": "Beta", "price": 2}],
    }, goal)


def test_r13_single_leaf_row_identity_blocks_task_text_label_swap():
    result = run_one_leaf_winner('"Beta" if a > b else "Alpha"')
    assert result.status == "abstained"
    assert "literal or ungrounded" in (result.reason or "")


def test_r13_inverse_comparison_direction_can_name_more_expensive_row():
    result = run_one_leaf_winner('"Beta" if a < b else "Alpha"')
    assert result.status == "completed", result.reason
    assert result.result == {"winner": "Alpha"}


def selection_plan(helper, expression):
    return {"actions": [
        leaf("rows", "read Alpha and Beta rows", "rows"),
        compute("price-a", f'{helper}(where(rows, "name", "==", "Alpha"), key="price")["price"]',
                {"rows": "@rows.output"}, ["rows"]),
        compute("price-b", f'{helper}(where(rows, "name", "==", "Beta"), key="price")["price"]',
                {"rows": "@rows.output"}, ["rows"]),
        compute("winner", expression,
                {"a": "@price-a.output", "b": "@price-b.output"}, ["price-a", "price-b"]),
        finish({"winner": "@winner.output"}, ["winner"]),
    ]}


def selection_rows():
    return {"rows": [
        {"name": "Alpha", "price": 8}, {"name": "Alpha", "price": 9},
        {"name": "Beta", "price": 2}, {"name": "Beta", "price": 3},
    ]}


def test_r13_winner_binding_through_max_selection_uses_selected_row_identities():
    result = run_plan(selection_plan("max", '"Beta" if a < b else "Alpha"'), selection_rows(),
                      "compare Alpha and Beta and determine which is more expensive")
    assert result.status == "completed", result.reason
    assert result.result == {"winner": "Alpha"}


def test_r13_winner_binding_through_min_selection_uses_comparison_direction():
    result = run_plan(selection_plan("min", '"Alpha" if a < b else "Beta"'), selection_rows(),
                      "compare Alpha and Beta and determine which is cheaper")
    assert result.status == "completed", result.reason
    assert result.result == {"winner": "Beta"}


def test_r13_related_nested_subject_price_is_refused_at_finish():
    plan = {"actions": [
        leaf("read", "read the main product", "product"),
        finish({"price": "@read.output.related.price"}, ["read"]),
    ]}
    result = run_plan(plan, {"read": {"related": {"price": 3}}},
                      "read the main product. Return JSON with keys: price (number).")
    assert result.status == "abstained"
    assert "subject container" in (result.reason or "")


@pytest.mark.parametrize("output,reference", [
    ({"price": 3}, "@read.output.price"),
    ({"main": {"price": 3}}, "@read.output.main.price"),
])
def test_r13_requested_subject_price_references_still_complete(output, reference):
    plan = {"actions": [
        leaf("read", "read the main product", "product"),
        finish({"price": reference}, ["read"]),
    ]}
    result = run_plan(plan, {"read": output},
                      "read the main product. Return JSON with keys: price (number).")
    assert result.status == "completed", result.reason
    assert result.result == {"price": 3}


def test_r13_compute_alias_cannot_launder_related_subject_price():
    plan = {"actions": [
        leaf("read", "read the main product", "product"),
        compute("price", "x", {"x": "@read.output.related.price"}, ["read"]),
        finish({"price": "@price.output"}, ["price"]),
    ]}
    result = run_plan(plan, {"read": {"related": {"price": 3}}},
                      "read the main product. Return JSON with keys: price (number).")
    assert result.status == "abstained"
    assert "subject container" in (result.reason or "")


def test_r13_same_url_equal_operand_values_count_as_distinct_subject_coverage():
    engine = TriagerEngine(complete=planner({"actions": []}), solve_step=lambda s, m, **k: receipt(s, None))
    engine._reset_run_state(commit_approved=False)
    engine._goal_text = "sum the monthly prices. Return JSON with keys: price (number)."
    def spec(action_id):
        return StepSpec(id=action_id, task="read monthly prices", site="one.test",
                        start_url="http://one.test/months")

    def note(action_id, output):
        leaf_spec = spec(action_id)
        leaf_receipt = receipt(leaf_spec, output)
        observed = engine._note_leaf_evidence(leaf_spec, leaf_receipt)
        engine.values[action_id] = {
            "status": "ok", "type": "run_step", "verified": True, "output": output,
        }
        return observed

    january = [{"month": "January", "price": 3}]
    february = [{"month": "February", "price": 3}]
    march = [{"month": "March", "price": 3}]

    assert note("january", january) is True
    assert note("february", february) is True
    assert note("march", march) is True
    assert note("repeat-february", february) is False
    assert note("changed-february", [{"month": "February", "price": 4}]) is False


def test_r13_first_attempt_unaudited_is_kept_in_triager_provider_telemetry():
    response = providers.LLMResponse(
        text="",
        json={"actions": [{"type": "abstain", "id": "stop", "result": None, "reason": "done"}]},
        provider="openai",
        billing_mode="api",
        model="gpt-6.1-sol",
        latency_s=0.1,
        usd=0.0,
        tokens=None,
        attempts=2,
        first_attempt_unaudited=True,
    )
    result = triage("answer", complete=lambda *args, **kwargs: response,
                    solve_step=lambda s, m, **kwargs: receipt(s, {}), plan_reuse=False)
    assert result.provider_responses[0]["first_attempt_unaudited"] is True
