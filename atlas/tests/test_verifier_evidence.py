"""Verifier-visible grounding notes for values accepted outside final page text."""
import json

from atlas import scriptgen as sg
from atlas.contract import StepSpec


def record_spec(schema=None):
    return StepSpec.from_task({
        "task": "Extract product rows", "site": "example.test", "start_url": "https://example.test/",
        "id": "records", "task_kind": "extract_records", "output_schema": schema or {"fields": ["title"]},
    })


def value_spec(schema):
    return StepSpec.from_task({
        "task": "Extract one object", "site": "example.test", "start_url": "https://example.test/",
        "id": "object", "task_kind": "extract_value", "output_schema": schema,
    })


def result_res(answer, **overrides):
    res = {"answer": answer, "error": None, "final_url": "https://example.test/items",
           "final_text": "truncated visible text", "full_text": "", "final_title": "Items",
           "final_links": [], "requests": [], "evidence": [], "downloads": []}
    res.update(overrides)
    return res


def test_attribute_grounding_note_is_included_in_verifier_input():
    res = result_res(
        [{"title": "A Light in the Attic"}],
        final_attributes=["A Light in the Attic"],
        final_attribute_details=[["a", "title", "A Light in the Attic"]],
    )
    assert sg.grounding(res, "example.test", record_spec()) is None
    notes = res.get("grounding_notes") or []
    assert notes and "A Light in the Attic" in notes[0] and "<a title=" in notes[0]
    verifier_input = sg.observe_text(res)
    assert "Grounding notes" in verifier_input and notes[0] in verifier_input


def test_href_numeric_and_earlier_page_grounding_notes_are_included():
    snapshots = [{"url": "https://example.test/catalogue/1", "title": "Catalogue",
                  "text": "Earlier-only catalogue value", "attributes": [], "links": []}]
    res = result_res(
        [{"url": "https://example.test/item/1", "price": "51.77", "title": "Earlier-only catalogue value"}],
        final_text="Price £51.77",
        final_links=[["Item one", "https://example.test/item/1"]],
        page_snapshots=snapshots,
    )
    spec = record_spec({"fields": ["url", "price", "title"]})
    assert sg.grounding(res, "example.test", spec) is None
    notes = "\n".join(res.get("grounding_notes") or [])
    assert 'href of link text "Item one"' in notes
    assert "51.77" in notes and "£51.77" in notes
    assert "earlier visited page https://example.test/catalogue/1" in notes


def test_value_without_any_grounding_still_fails_before_the_verifier():
    res = result_res([{"title": "Invented Full Title"}], final_attributes=["A Different Title"])
    why = sg.grounding(res, "example.test", record_spec())
    assert why and "not grounded verbatim" in why
    assert "grounding_notes" not in res


def test_object_answer_numeric_strings_are_coerced_before_verification():
    schema = {"properties": {"publication_year": {"type": "integer"}, "rating": {"type": "number"}}}
    res = result_res(
        {"publication_year": "2024", "rating": "4.5"},
        final_text="Publication year 2024 Rating 4.5",
    )
    assert sg.grounding(res, "example.test", value_spec(schema)) is None
    assert res["answer"] == {"publication_year": 2024, "rating": 4.5}
    verifier_input = sg.observe_text(res)
    assert '"publication_year": 2024' in verifier_input and '"rating": 4.5' in verifier_input


def test_object_answer_fractional_integer_string_is_an_output_contract_failure():
    schema = {"properties": {"publication_year": {"type": "integer"}}}
    res = result_res({"publication_year": "2024.5"}, final_text="Publication year 2024.5")
    why = sg.grounding(res, "example.test", value_spec(schema))
    assert why and "publication_year" in why and "schema type integer" in why
    assert res["answer"] == {"publication_year": "2024.5"}


def json_capture(title, url="https://example.test/api/items"):
    return [{"url": url, "status": 200, "json": {"items": [{"title": title}]}}]


def test_trailing_space_json_string_is_exactly_grounded_with_visible_boundaries():
    title = "Trailing Title  "
    res = result_res([{"title": title}], final_text="Trailing Title",
                     network_json=json_capture(title))
    assert sg.grounding(res, "example.test", record_spec()) is None
    matches = res.get("json_exact_matches") or []
    assert matches and matches[0]["kind"] == "json_exact_match"
    assert matches[0]["value"] == title and matches[0]["url"].endswith("/api/items")
    assert matches[0]["path"] == "$.items[0].title"
    notes = "\n".join(res.get("grounding_notes") or [])
    assert "json_exact_match" in notes and '"Trailing Title  "' in notes
    assert "$.items[0].title" in notes
    verifier_input = sg.observe_text(res)
    assert '"Trailing Title  "' in verifier_input

    out = {"answer": res["answer"], "verified": True, "ok_run": True, "shots": 1, "errors": [],
           "last_run": res}
    receipt = sg.contract.receipt_from_solve(record_spec(), out, site="example.test")
    rows = [e for e in receipt.evidence.get("evidence", []) if e.get("label") == "json_exact_match"]
    assert rows and rows[0]["value"] == title and rows[0]["quote"] == '"Trailing Title  "'
    assert rows[0]["path"] == "$.items[0].title"


def test_literal_unicode_escape_answer_is_refused_when_decoded_json_value_exists():
    corrupted = "Les Mis\\u00e9rables"
    res = result_res([{"title": corrupted}], final_text="No rendered title here",
                     network_json=json_capture("Les Misérables"))
    why = sg.grounding(res, "example.test", record_spec())
    assert why and "unicode_escape_mismatch" in why
    assert json.dumps(corrupted, ensure_ascii=False) in why and json.dumps("Les Misérables", ensure_ascii=False) in why
    assert "json_exact_matches" not in res


def test_wrong_json_string_is_still_refused_and_records_no_exact_match():
    res = result_res([{"title": "Wrong Title"}], final_text="No rendered title here",
                     network_json=json_capture("Right Title"))
    why = sg.grounding(res, "example.test", record_spec())
    assert why and "not grounded verbatim" in why
    assert "json_exact_matches" not in res
    assert "grounding_notes" not in res
