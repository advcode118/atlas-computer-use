"""Recall regressions: ordinary legitimate read/compute plans must still complete.

These tests are offline end-to-end engine runs with a fake planner and fake verified leaf
receipts. They guard against precision hardening becoming so conservative that normal evidence
selection no longer reaches finish.
"""

import json

from atlas.contract import ExecutionReceipt, infer_output_type
from atlas.compass import triage
from atlas.compass.engine import CompassEngine
from atlas.compass.models import GoalSpec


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
    state = {"i": 0}

    def complete(model, system, prompt, json_schema=None, timeout_s=180):
        if isinstance(plan, list) and all(isinstance(item, dict) and "actions" in item for item in plan):
            response = plan[min(state["i"], len(plan) - 1)]
            state["i"] += 1
        else:
            response = plan
        return {"json": response, "text": "", "usd": 0.0, "latency_s": 0.0, "attempts": 1}
    return complete


def leaf(action_id, slug):
    return {
        "type": "run_step",
        "id": action_id,
        "task": f"read the records on {slug}",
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


def test_recall_compare_two_prices_from_two_pages_and_name_winner():
    plan = {"actions": [
        leaf("page-a", "a"),
        leaf("page-b", "b"),
        compute("price-a", 'first(where(rows1, "title", "==", "Title A"))["price"]',
                {"rows1": "@page-a.output"}, ["page-a"]),
        compute("price-b", 'first(where(rows2, "title", "==", "Title B"))["price"]',
                {"rows2": "@page-b.output"}, ["page-b"]),
        compute("winner", '"Title A" if a > b else "Title B"',
                {"a": "@price-a.output", "b": "@price-b.output"}, ["price-a", "price-b"]),
        finish({"winner": "@winner.output"}, ["winner"]),
    ]}
    result = run_plan(plan, {
        "page-a": [{"title": "Title A", "price": 5}],
        "page-b": [{"title": "Title B", "price": 3}],
    }, "choose Title A or Title B")
    assert result.status == "completed", result.reason
    assert result.result == {"winner": "Title A"}


def test_recall_pick_earlier_of_two_dates_and_name_item():
    plan = {"actions": [
        leaf("date-a", "dates/a"),
        leaf("date-b", "dates/b"),
        compute("date-a-value", 'first(where(rows1, "item", "==", "Alpha"))["date"]',
                {"rows1": "@date-a.output"}, ["date-a"]),
        compute("date-b-value", 'first(where(rows2, "item", "==", "Beta"))["date"]',
                {"rows2": "@date-b.output"}, ["date-b"]),
        compute("earlier", '"Alpha" if a < b else "Beta"',
                {"a": "@date-a-value.output", "b": "@date-b-value.output"}, ["date-a-value", "date-b-value"]),
        finish({"item": "@earlier.output"}, ["earlier"]),
    ]}
    result = run_plan(plan, {
        "date-a": [{"item": "Alpha", "date": "2026-02-10"}],
        "date-b": [{"item": "Beta", "date": "2026-01-15"}],
    }, "choose Alpha or Beta")
    assert result.status == "completed", result.reason
    assert result.result == {"item": "Beta"}


def test_recall_sum_column_and_report_max_row_name():
    plan = {"actions": [
        leaf("rows", "prices"),
        compute("total", 'sum(pluck(rows, "price"))', {"rows": "@rows.output"}, ["rows"]),
        compute("top", 'max(rows, key="price")["name"]', {"rows": "@rows.output"}, ["rows"]),
        finish({"total": "@total.output", "max_row": "@top.output"}, ["total", "top"]),
    ]}
    result = run_plan(plan, {
        "rows": [{"name": "small", "price": 2}, {"name": "large", "price": 7}],
    }, "sum the prices and name the most expensive row")
    assert result.status == "completed", result.reason
    assert result.result == {"total": 9, "max_row": "large"}


def test_recall_negated_commit_read_only_goal_completes():
    plan = {"actions": [
        leaf("search", "search"),
        finish({"cheapest": "@search.output.cheapest"}, ["search"]),
    ]}
    result = run_plan(plan, {
        "search": {"cheapest": "Alpha", "price": 3},
    }, "Search for X using the search form and find the cheapest. Do NOT select or purchase any item.")
    assert result.status == "completed", result.reason
    assert result.result == {"cheapest": "Alpha"}


def test_recall_winner_label_in_ordinary_comparative_goal_wording():
    plan = {"actions": [
        leaf("scifi", "science-fiction"),
        leaf("poetry", "poetry"),
        compute("scifi-price", 'max(pluck(rows1, "price"))',
                {"rows1": "@scifi.output"}, ["scifi"]),
        compute("poetry-price", 'max(pluck(rows2, "price"))',
                {"rows2": "@poetry.output"}, ["poetry"]),
        compute("winner", '"Science Fiction" if a > b else "Poetry"',
                {"a": "@scifi-price.output", "b": "@poetry-price.output"}, ["scifi-price", "poetry-price"]),
        finish({"winner_category": "@winner.output"}, ["winner"]),
    ]}
    result = run_plan(plan, {
        "scifi": [{"title": "Slow States", "price": 51.77}],
        "poetry": [{"title": "Tipping the Velvet", "price": 53.74}],
    }, "inspect Science Fiction and Poetry, find the highest price in each, and determine which category wins")
    assert result.status == "completed", result.reason
    assert result.result == {"winner_category": "Poetry"}


def test_recall_conditional_selects_winning_verified_record_field():
    plan = {"actions": [
        leaf("page-a", "a"),
        leaf("page-b", "b"),
        compute("row-a", 'first(where(rows1, "item", "==", "Alpha"))',
                {"rows1": "@page-a.output"}, ["page-a"]),
        compute("row-b", 'first(where(rows2, "item", "==", "Beta"))',
                {"rows2": "@page-b.output"}, ["page-b"]),
        compute("winner-title", 'rowA["title"] if rowA["price"] > rowB["price"] else rowB["title"]',
                {"rowA": "@row-a.output", "rowB": "@row-b.output"}, ["row-a", "row-b"]),
        finish({"winner": "@winner-title.output"}, ["winner-title"]),
    ]}
    result = run_plan(plan, {
        "page-a": [{"item": "Alpha", "title": "Alpha title", "price": 5}],
        "page-b": [{"item": "Beta", "title": "Beta title", "price": 3}],
    }, "compare Alpha and Beta and report the title of the more expensive item")
    assert result.status == "completed", result.reason
    assert result.result == {"winner": "Alpha title"}


def test_precision_winner_label_refused_when_comparison_inputs_share_an_origin():
    plan = {"actions": [
        leaf("page", "prices"),
        compute("winner", '"Alpha" if a > b else "Beta"',
                {"a": "@page.output.price", "b": "@page.output.price"}, ["page"]),
        finish({"winner": "@winner.output"}, ["winner"]),
    ]}
    result = run_plan(plan, {
        "page": {"price": 5},
    }, "compare Alpha and Beta and determine which wins")
    assert result.status == "abstained"
    assert "ungrounded" in (result.reason or "")


def test_precision_partial_label_in_longer_goal_phrase_is_refused():
    plan = {"actions": [
        leaf("page-a", "a"),
        leaf("page-b", "b"),
        compute("winner", '"Alpha" if a > b else "Beta"',
                {"a": "@page-a.output.price", "b": "@page-b.output.price"}, ["page-a", "page-b"]),
        finish({"winner": "@winner.output"}, ["winner"]),
    ]}
    result = run_plan(plan, {
        "page-a": {"price": 5},
        "page-b": {"price": 3},
    }, "compare Alpha Prime and Beta Prime and determine which wins")
    assert result.status == "abstained"
    assert "ungrounded" in (result.reason or "")


def test_required_output_coverage_is_shown_to_planner_after_verification():
    prompts = []
    systems = []
    responses = [
        {"actions": [leaf("read", "answer")]},
        {"actions": [finish({"answer": "@read.output.answer"}, ["read"])]},
    ]
    state = {"i": 0}

    def complete(model, system, prompt, json_schema=None, timeout_s=180):
        systems.append(system)
        prompts.append(json.loads(prompt))
        response = responses[min(state["i"], len(responses) - 1)]
        state["i"] += 1
        return {"json": response, "text": "", "usd": 0.0, "latency_s": 0.0, "attempts": 1}

    def solve(spec, model, **kwargs):
        return receipt(spec, {"answer": 3})

    result = triage("read the answer. Return JSON with keys: answer (number).",
                    complete=complete, solve_step=solve, plan_reuse=False)
    assert result.status == "completed", result.reason
    assert len(prompts) == 2
    row = next(item for item in prompts[1]["required_output_coverage"] if item["key"] == "answer")
    assert row == {"key": "answer", "covered": True, "evidence_ids": ["read"]}
    assert prompts[1]["all_required_output_fields_covered"] is True
    assert "Never re-extract a field that is already verified" in systems[0]


def test_same_url_reextraction_without_new_required_field_does_not_count_as_progress():
    responses = []
    for index in range(4):
        responses.append({"actions": [{
            "type": "run_step", "id": f"r{index}", "task": f"read noise extraction {index}",
            "site": "one.test", "start_url": "http://one.test/",
        }]})

    def solve(spec, model, **kwargs):
        if spec.id == "r0":
            return receipt(spec, {"answer": 1})
        return receipt(spec, {"noise": spec.id})

    result = triage("read the page. Return JSON with keys: answer (number), other (number).",
                    complete=planner(responses), solve_step=solve, plan_reuse=False, no_progress_turns=2,
                    max_abstain_audits=0)
    assert result.status == "abstained"
    assert result.reason == "no progress"
    assert result.planner_calls == 3


def test_same_url_reextraction_adding_a_missing_required_field_counts_as_progress():
    responses = [
        {"actions": [{
            "type": "run_step", "id": "r0", "task": "read answer", "site": "one.test", "start_url": "http://one.test/",
        }]},
        {"actions": [{
            "type": "run_step", "id": "r1", "task": "read other", "site": "one.test", "start_url": "http://one.test/",
        }]},
        {"actions": [finish({"answer": "@r0.output.answer", "other": "@r1.output.other"}, ["r0", "r1"])]},
    ]

    def solve(spec, model, **kwargs):
        return receipt(spec, {"answer": 1} if spec.id == "r0" else {"other": 2})

    engine = CompassEngine(complete=planner(responses), solve_step=solve)
    result = engine.run(GoalSpec("read the page. Return JSON with keys: answer (number), other (number).", plan_reuse=False))
    assert result.status == "completed", result.reason
    assert result.result == {"answer": 1, "other": 2}
    assert engine._progress_counters["leaf"] == 2


def test_finish_null_and_false_with_empty_records_absence_evidence_completes():
    """S6-style hidden negative: a verified empty extraction permits found:false plus nulls."""
    plan = {"actions": [
        {"type": "run_step", "id": "search", "task": "search for the product", "site": "one.test",
         "start_url": "http://one.test/"},
        finish({"found": False, "price": None, "upc": None}, ["search"]),
    ]}

    def solve(spec, model, **kwargs):
        return receipt(spec, [])

    result = triage("find the product price. Return JSON with keys: found (bool), price, upc.",
                    complete=planner(plan), solve_step=solve, plan_reuse=False)
    assert result.status == "completed", result.reason
    assert result.result == {"found": False, "price": None, "upc": None}


def test_finish_false_with_not_found_receipt_completes():
    plan = {"actions": [
        {"type": "run_step", "id": "search", "task": "search for the item", "site": "one.test",
         "start_url": "http://one.test/"},
        finish({"exists": False, "detail": None}, ["search"]),
    ]}

    def solve(spec, model, **kwargs):
        return receipt(spec, {"status": "not_found", "records": []})

    result = triage("does the item exist?", complete=planner(plan), solve_step=solve, plan_reuse=False)
    assert result.status == "completed", result.reason
    assert result.result == {"exists": False, "detail": None}


def test_finish_false_without_absence_evidence_is_refused():
    plan = {"actions": [
        {"type": "run_step", "id": "search", "task": "search for the item", "site": "one.test",
         "start_url": "http://one.test/"},
        finish({"found": False}, ["search"]),
    ]}

    def solve(spec, model, **kwargs):
        # Non-empty records: no absence evidence at all.
        return receipt(spec, [{"title": "something"}])

    result = triage("does the item exist?", complete=planner(plan), solve_step=solve, plan_reuse=False)
    assert result.status == "abstained"
    assert "literal or ungrounded" in (result.reason or "")


def test_finish_true_without_evidence_remains_refused():
    plan = {"actions": [
        {"type": "run_step", "id": "search", "task": "search for the item", "site": "one.test",
         "start_url": "http://one.test/"},
        finish({"found": True}, ["search"]),
    ]}

    def solve(spec, model, **kwargs):
        return receipt(spec, [])

    result = triage("does the item exist?", complete=planner(plan), solve_step=solve, plan_reuse=False)
    assert result.status == "abstained"
    assert "literal or ungrounded" in (result.reason or "")


def test_precision_swapped_winner_labels_are_refused():
    plan = {"actions": [
        leaf("page-a", "a"),
        leaf("page-b", "b"),
        compute("winner", '"Beta" if a > b else "Alpha"',
                {"a": "@page-a.output.price", "b": "@page-b.output.price"}, ["page-a", "page-b"]),
        finish({"winner": "@winner.output"}, ["winner"]),
    ]}
    result = run_plan(plan, {
        "page-a": {"title": "Alpha", "price": 9},
        "page-b": {"title": "Beta", "price": 2},
    }, "compare Alpha and Beta and determine which is more expensive")
    assert result.status == "abstained"


def test_precision_negative_index_same_origin_is_not_a_comparison():
    plan = {"actions": [
        leaf("rows", "rows"),
        compute("winner", '"Alpha" if a > b else "Beta"',
                {"a": "@rows.output.0.price", "b": "@rows.output.-1.price"}, ["rows"]),
        finish({"winner": "@winner.output"}, ["winner"]),
    ]}
    result = run_plan(plan, {
        "rows": [{"title": "Alpha", "price": 9}],
    }, "compare Alpha and Beta and determine which is more expensive")
    assert result.status == "abstained"


def test_recall_tea_and_black_tea_are_legitimate_when_each_is_record_bound():
    plan = {"actions": [
        leaf("tea", "tea"),
        leaf("black-tea", "black-tea"),
        compute("winner", '"Tea" if a > b else "Black Tea"',
                {"a": "@tea.output.price", "b": "@black-tea.output.price"}, ["tea", "black-tea"]),
        finish({"winner": "@winner.output"}, ["winner"]),
    ]}
    result = run_plan(plan, {
        "tea": {"title": "Tea", "price": 8},
        "black-tea": {"title": "Black Tea", "price": 3},
    }, "compare Tea and Black Tea and determine which is more expensive")
    assert result.status == "completed", result.reason
    assert result.result == {"winner": "Tea"}


def test_precision_compute_not_null_input_is_ungrounded():
    plan = {"actions": [
        leaf("page", "item"),
        compute("stock", "not x", {"x": "@page.output.stock"}, ["page"]),
        finish({"in_stock": "@stock.output"}, ["stock"]),
    ]}
    result = run_plan(plan, {"page": {"stock": None}}, "is the item in stock?")
    assert result.status == "abstained"


def test_precision_finish_null_and_false_cannot_contradict_cited_product_evidence():
    plan = {"actions": [
        leaf("product", "product"),
        leaf("unrelated", "unrelated"),
        finish({"found": False, "price": None}, ["product", "unrelated"]),
    ]}

    def solve(spec, model, **kwargs):
        output = {"title": "Product A", "found": True, "price": 9} if spec.id == "product" else []
        return receipt(spec, output)

    result = triage("find Product A and report found and price", complete=planner(plan), solve_step=solve,
                    plan_reuse=False)
    assert result.status == "abstained"


def test_recall_optional_sparse_row_field_can_be_selected():
    plan = {"actions": [
        leaf("rows", "rows"),
        compute("upc", 'first(where(rows, "name", "==", "Beta"))["upc"]', {"rows": "@rows.output"}, ["rows"]),
        finish({"upc": "@upc.output"}, ["upc"]),
    ]}
    result = run_plan(plan, {
        "rows": [{"name": "Alpha", "price": 2}, {"name": "Beta", "price": 3, "upc": "u-2"}],
    }, "read the rows and report Beta's optional upc")
    assert result.status == "completed", result.reason
    assert result.result == {"upc": "u-2"}


def test_coverage_does_not_unwrap_related_subject_fields_and_same_url_values_are_progress():
    from atlas.contract import StepSpec
    from atlas.compass.engine import CompassEngine

    engine = CompassEngine(complete=planner({"actions": []}), solve_step=lambda s, m, **k: receipt(s, None))
    engine._reset_run_state(commit_approved=False)
    engine._goal_text = "sum the monthly prices"
    spec = StepSpec(id="months", task="read monthly prices", site="one.test", start_url="http://one.test/months")

    related = receipt(spec, {"related": {"price": 2}})
    assert engine._leaf_required_key_hits(spec, related.output) == set()

    january = receipt(spec, [{"month": "January", "price": 2}])
    february = receipt(spec, [{"month": "February", "price": 3}])
    repeat = receipt(spec, [{"month": "February", "price": 3}])
    assert engine._note_leaf_evidence(spec, january) is True
    assert engine._note_leaf_evidence(spec, february) is True
    assert engine._note_leaf_evidence(spec, repeat) is False


def test_recall_two_leaf_pep_labels_bind_by_single_entity_url_slug():
    plan = {"actions": [
        leaf("pep8", "pep-0008"),
        leaf("pep20", "pep-0020"),
        compute("earlier", '"PEP 8" if year8 < year20 else "PEP 20"',
                {"year8": "@pep8.output.year", "year20": "@pep20.output.year"}, ["pep8", "pep20"]),
        finish({"earlier_pep": "@earlier.output"}, ["earlier"]),
    ]}
    result = run_plan(plan, {
        "pep8": {"number": 8, "year": 2001},
        "pep20": {"number": 20, "year": 2004},
    }, "Which of PEP 8 and PEP 20 is earlier?")
    assert result.status == "completed", result.reason
    assert result.result == {"earlier_pep": "PEP 8"}


def test_precision_two_leaf_pep_labels_swapped_relative_to_urls_are_refused():
    plan = {"actions": [
        leaf("pep8", "pep-0008"),
        leaf("pep20", "pep-0020"),
        compute("earlier", '"PEP 20" if year8 < year20 else "PEP 8"',
                {"year8": "@pep8.output.year", "year20": "@pep20.output.year"}, ["pep8", "pep20"]),
        finish({"earlier_pep": "@earlier.output"}, ["earlier"]),
    ]}
    result = run_plan(plan, {
        "pep8": {"number": 8, "year": 2001},
        "pep20": {"number": 20, "year": 2004},
    }, "Which of PEP 8 and PEP 20 is earlier?")
    assert result.status == "abstained"
    assert "literal or ungrounded" in (result.reason or "")


def test_precision_one_leaf_two_pep_entities_cannot_use_leaf_text_label_binding():
    shared_leaf = dict(leaf("peps", "pep-index"), task="read PEP 8 and PEP 20")
    plan = {"actions": [
        shared_leaf,
        compute("earlier", '"PEP 20" if year8 < year20 else "PEP 8"',
                {"year8": "@peps.output.0.year", "year20": "@peps.output.1.year"}, ["peps"]),
        finish({"earlier_pep": "@earlier.output"}, ["earlier"]),
    ]}
    result = run_plan(plan, {
        "peps": [{"number": 8, "year": 2001}, {"number": 20, "year": 2004}],
    }, "Which of PEP 8 and PEP 20 is earlier?")
    assert result.status == "abstained"
    assert "literal or ungrounded" in (result.reason or "")
