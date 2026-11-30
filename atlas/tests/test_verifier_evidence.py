"""Verifier-visible grounding notes for values accepted outside final page text."""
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
