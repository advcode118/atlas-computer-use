"""Recall regressions: ordinary legitimate read/compute plans must still complete.

These tests are offline end-to-end engine runs with a fake planner and fake verified leaf
receipts. They guard against precision hardening becoming so conservative that normal evidence
selection no longer reaches finish.
"""

from atlas.contract import ExecutionReceipt, infer_output_type
from atlas.triager import triage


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
