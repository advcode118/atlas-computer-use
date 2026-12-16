"""Record grounding acceptance and precision tests for attributes, URLs, pages, numbers and typed fields."""
import http.server
import threading
from pathlib import Path
from textwrap import dedent, indent
from types import SimpleNamespace
from urllib.parse import urlparse

import pytest

from atlas import runtime
from atlas import scriptgen as sg
from atlas.contract import StepSpec, validate_records_grounding

ATLAS = Path(__file__).resolve().parents[1]
RT_SOURCE = (ATLAS / "atlas" / "rt.py").read_text(encoding="utf-8")


def test_attribute_value_grounds_full_link_title():
    records = [{"title": "A Light in the Attic"}]
    assert validate_records_grounding(
        records, "A Light in the ...", attribute_values=["A Light in the Attic"]) is None


@pytest.mark.parametrize("attribute", ["aria-label", "alt", "value"])
def test_attribute_value_grounds_other_supported_attributes(attribute):
    # The runtime does not retain attribute names in its evidence set; each supported attribute is captured
    # into the same exact-match value set. This table documents that contract for all four names.
    values = {"aria-label": "Full aria label", "alt": "Full image alt", "value": "Visible input value"}
    assert validate_records_grounding(
        [{"field": values[attribute]}], "truncated visible text", attribute_values=[values[attribute]]) is None


def test_attribute_grounding_is_exact_not_a_prefix_match():
    why = validate_records_grounding(
        [{"title": "A Light in the Attic"}], "A Light in the ...")
    assert why and "not grounded verbatim" in why
    why = validate_records_grounding(
        [{"title": "A Light in the Attic"}], "A Light in the ...",
        attribute_values=["A Light in the Attic special edition"])
    assert why and "not grounded verbatim" in why


def test_relative_url_grounding_resolves_against_the_page_url():
    page_url = "https://shop.test/catalogue/page-1/index.html"
    links = [["A Light in the Attic", "https://shop.test/some-item_837/index.html"]]
    records = [{"url": "../../../some-item_837/index.html"}]
    assert validate_records_grounding(records, "", links, page_url=page_url) is None
    assert validate_records_grounding(
        [{"url": "https://shop.test/some-item_837/index.html"}], "", links, page_url=page_url) is None


def test_unlinked_absolute_or_relative_url_is_rejected():
    page_url = "https://shop.test/catalogue/page-1/index.html"
    links = [["A Light in the Attic", "https://shop.test/some-item_837/index.html"]]
    for value in ("../../../other-item_999/index.html", "https://shop.test/other-item_999/index.html"):
        why = validate_records_grounding([{"url": value}], "", links, page_url=page_url)
        assert why and "not grounded verbatim" in why
    visible_but_unlinked = "https://shop.test/other-item_999/index.html"
    why = validate_records_grounding(
        [{"url": visible_but_unlinked}], "visible page text without the URL", [], page_url=page_url)
    assert why and "not grounded verbatim" in why


def test_absolute_url_does_not_match_the_same_path_on_another_host():
    page_url = "https://shop.test/catalogue/page-1/index.html"
    links = [["Item", "https://shop.test/some-item_837/index.html"]]
    why = validate_records_grounding(
        [{"url": "https://other-shop.test/some-item_837/index.html"}], "", links, page_url=page_url)
    assert why and "not grounded verbatim" in why


def test_slash_separated_date_text_is_not_treated_as_a_link():
    assert validate_records_grounding([{"date": "10/12/2026"}], "closing date 10/12/2026") is None


def test_multi_page_snapshots_supply_text_attributes_and_hrefs():
    snapshots = [
        {"url": "https://shop.test/catalogue/page-1", "title": "Catalogue",
         "text": "A Light in the ... Price £51.77",
         "attributes": ["A Light in the Attic"],
         "links": [["A Light in the ...", "https://shop.test/some-item_837/index.html"]]},
        {"url": "https://shop.test/catalogue/page-2", "title": "Catalogue page 2",
         "text": "Other rows", "attributes": [], "links": []},
    ]
    records = [{
        "title": "A Light in the Attic",
        "url": "../../../some-item_837/index.html",
        "price": "51.77",
    }]
    assert validate_records_grounding(
        records, "final page only", [], page_url="https://shop.test/detail/final",
        page_snapshots=snapshots) is None


def test_value_absent_from_every_visited_page_is_rejected():
    snapshots = [{"url": "https://shop.test/page-1", "text": "earlier page text", "attributes": [], "links": []}]
    why = validate_records_grounding(
        [{"title": "value nowhere on the visited pages"}], "final page text", page_snapshots=snapshots)
    assert why and "not grounded verbatim" in why


def test_truncated_multi_page_capture_falls_back_to_final_page_only():
    snapshots = [{"url": "https://shop.test/page-1", "text": "earlier only", "attributes": [], "links": []}]
    assert validate_records_grounding(
        [{"title": "earlier only"}], "final page only", page_snapshots=snapshots) is None
    why = validate_records_grounding(
        [{"title": "earlier only"}], "final page only", page_snapshots=snapshots,
        page_snapshots_truncated=True)
    assert why and "not grounded verbatim" in why
    truncated_snapshot = [{**snapshots[0], "truncated": True}]
    why = validate_records_grounding(
        [{"title": "earlier only"}], "final page only", page_snapshots=truncated_snapshot)
    assert why and "not grounded verbatim" in why


@pytest.mark.parametrize("value,page", [
    ("24.99", "Total $24.99"),
    ("51.77", "Price £51.77"),
    ("1234", "1,234 in stock"),
    ("1,234", "1,234 in stock"),
    (1234, "1,234 in stock"),
])
def test_numeric_values_match_the_same_quantity_on_the_page(value, page):
    assert validate_records_grounding([{"number": value}], page) is None


@pytest.mark.parametrize("value,page", [
    ("4.99", "Total $24.99"),
    ("24.9", "Total $24.99"),
    ("123", "1,234 in stock"),
    ("1235", "1,234 in stock"),
])
def test_numeric_values_never_match_inside_or_near_a_different_number(value, page):
    why = validate_records_grounding([{"number": value}], page)
    assert why and "not grounded verbatim" in why


def test_boolean_value_is_accepted_only_with_row_associated_value_evidence():
    schema = {"fields": ["in_stock"], "properties": {"in_stock": {"type": "boolean"}}}
    assert validate_records_grounding([{"name": "Alpha", "in_stock": True}], "Alpha\tIn stock: yes",
                                      schema=schema) is None
    assert validate_records_grounding([{"name": "Alpha", "in_stock": False}], "Alpha - in stock: no",
                                      schema=schema) is None
    table = "Name\tDelivery\tIn stock\nAlpha\tno\tyes\nBeta\tyes\tno"
    assert validate_records_grounding([{"name": "Alpha", "in_stock": True}], table, schema=schema) is None
    assert validate_records_grounding([{"name": "Beta", "in_stock": False}], table, schema=schema) is None

    for page in ("Alpha status unknown", "Beta yes\nAlpha unknown", "Alpha nobody applied", "Alpha yes",
                 "Alpha\tDelivery: no\tReturns: yes", table.replace("In stock", "Returns")):
        why = validate_records_grounding([{"name": "Alpha", "in_stock": True}], page, schema=schema)
        assert why and "boolean without evidence" in why


def test_boolean_value_can_use_a_captured_row_control_state():
    schema = {"fields": ["in_stock"], "properties": {"in_stock": {"type": "boolean"}}}
    record = [{"name": "Alpha", "in_stock": True}]
    controls = [{"label": "Alpha in stock", "checked": True}]
    assert validate_records_grounding(record, "Alpha", schema=schema, control_states=controls) is None
    why = validate_records_grounding(record, "Alpha", schema=schema,
                                     control_states=[{"label": "Beta in stock", "checked": True}])
    assert why and "boolean without evidence" in why


def test_boolean_value_is_rejected_without_a_boolean_schema_field():
    string_schema = {"fields": ["in_stock"], "properties": {"in_stock": {"type": "string"}}}
    for schema in (None, {"fields": ["in_stock"]}, string_schema):
        why = validate_records_grounding([{"in_stock": True}], "", schema=schema)
        assert why and "'in_stock'" in why


def record_spec(schema):
    return StepSpec.from_task({
        "task": "Extract product rows", "site": "example.test", "start_url": "https://example.test/",
        "id": "records", "task_kind": "extract_records", "output_schema": schema,
    })


def result_res(answer, **overrides):
    res = {"answer": answer, "error": None, "final_url": "https://example.test/items",
           "final_text": "Price £51.77 Count 1,234", "full_text": "", "final_title": "Items",
           "final_links": [], "requests": [], "evidence": [], "downloads": []}
    res.update(overrides)
    return res


def value_spec(schema):
    return StepSpec.from_task({
        "task": "Extract airport facts", "site": "example.test", "start_url": "https://example.test/",
        "id": "facts", "task_kind": "extract_value", "output_schema": schema,
    })


def nested_runway_schema():
    return {
        "type": "object",
        "required": ["airport_name", "runways"],
        "properties": {
            "airport_name": {"type": "string"},
            "runways": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["runway", "length_ft", "width_ft"],
                    "additionalProperties": False,
                    "properties": {
                        "runway": {"type": "string"},
                        "length_ft": {"type": "number"},
                        "width_ft": {"type": "number"},
                    },
                },
            },
        },
    }


def nested_runway_answer():
    return {
        "airport_name": "John F Kennedy International Airport",
        "runways": [
            {"runway": "13R/31L", "length_ft": 14511, "width_ft": 200},
            {"runway": "4L/22R", "length_ft": 12079, "width_ft": 200},
        ],
    }


def nested_runway_page():
    return "\n".join([
        "John F Kennedy International Airport",
        "Runway 13R/31L Dimensions: 14511 x 200 ft.",
        "Runway 4L/22R Dimensions: 12079 x 200 ft.",
    ])


def test_numeric_object_scalar_is_grounded_like_record_numeric_fields():
    schema = {"fields": ["elevation_ft"], "field_types": {"elevation_ft": "number"}}
    res = result_res({"elevation_ft": 13}, final_text="Elevation: 13 ft. / 4.0 m (surveyed)", full_text="")
    assert sg.grounding(res, "example.test", value_spec(schema)) is None

    res = result_res({"elevation_ft": 9999}, final_text="Elevation: 13 ft. / 4.0 m (surveyed)", full_text="")
    why = sg.grounding(res, "example.test", value_spec(schema))
    assert why and "elevation_ft" in why and "not verbatim" in why


def test_nested_record_list_field_is_grounded_like_records():
    res = result_res(nested_runway_answer(), final_text=nested_runway_page(), full_text="")
    assert sg.grounding(res, "example.test", value_spec(nested_runway_schema())) is None


def test_nested_record_list_uses_compact_nested_item_schema():
    schema = {
        "fields": ["elevation_ft", "runways"],
        "field_types": {"elevation_ft": "number", "runways": "list"},
        "runways": {
            "fields": ["designator", "length_ft", "width_ft"],
            "field_types": {"length_ft": "integer", "width_ft": "integer"},
        },
    }
    answer = {"elevation_ft": 13, "runways": [
        {"designator": "13R/31L", "length_ft": 14511, "width_ft": 200},
    ]}
    page = "Elevation: 13 ft.\nRunway 13R/31L Dimensions: 14511 x 200 ft."
    res = result_res(answer, final_text=page, full_text="")
    assert sg.grounding(res, "example.test", value_spec(schema)) is None

    bad = {"elevation_ft": 13, "runways": [
        {"designator": "13R/31L", "length_ft": "14511 x 200 ft.", "width_ft": 200},
    ]}
    res = result_res(bad, final_text=page, full_text="")
    why = sg.grounding(res, "example.test", value_spec(schema))
    assert why and "runways" in why and "schema type" in why


def test_nested_record_list_field_accepts_null_but_not_as_only_row_content():
    answer = nested_runway_answer()
    answer["runways"][0]["width_ft"] = None
    res = result_res(answer, final_text=nested_runway_page(), full_text="")
    assert sg.grounding(res, "example.test", value_spec(nested_runway_schema())) is None

    answer = nested_runway_answer()
    answer["runways"][0] = {"runway": None, "length_ft": None, "width_ft": None}
    res = result_res(answer, final_text=nested_runway_page(), full_text="")
    why = sg.grounding(res, "example.test", value_spec(nested_runway_schema()))
    assert why and "runways" in why and "no non-null scalar" in why


def test_declared_nested_record_list_is_not_empty_unless_schema_allows_it():
    answer = nested_runway_answer()
    answer["runways"] = []
    res = result_res(answer, final_text=nested_runway_page(), full_text="")
    why = sg.grounding(res, "example.test", value_spec(nested_runway_schema()))
    assert why and "runways" in why and "needs 1-" in why

    schema = nested_runway_schema()
    schema["properties"]["runways"]["minItems"] = 0
    res = result_res(answer, final_text=nested_runway_page(), full_text="")
    assert sg.grounding(res, "example.test", value_spec(schema)) is None


def test_nested_record_list_field_rejects_fabricated_values():
    answer = nested_runway_answer()
    answer["runways"][0]["length_ft"] = 99999
    res = result_res(answer, final_text=nested_runway_page(), full_text="")
    why = sg.grounding(res, "example.test", value_spec(nested_runway_schema()))
    assert why and "runways" in why and "not grounded verbatim" in why


def test_nested_record_list_field_uses_item_schema_types_and_strict_keys():
    answer = nested_runway_answer()
    answer["runways"][0]["runway"], answer["runways"][0]["length_ft"] = (
        answer["runways"][0]["length_ft"], answer["runways"][0]["runway"])
    res = result_res(answer, final_text=nested_runway_page(), full_text="")
    why = sg.grounding(res, "example.test", value_spec(nested_runway_schema()))
    assert why and "runways" in why and "schema type" in why

    answer = nested_runway_answer()
    answer["runways"][0]["surface"] = "concrete"
    page = nested_runway_page() + "\nSurface: concrete"
    res = result_res(answer, final_text=page, full_text="")
    why = sg.grounding(res, "example.test", value_spec(nested_runway_schema()))
    assert why and "runways" in why and "not allowed by strict_fields" in why


def test_nested_record_list_field_rejects_mixed_or_deep_items():
    answer = nested_runway_answer()
    answer["runways"][0] = "13R/31L"
    res = result_res(answer, final_text=nested_runway_page(), full_text="")
    why = sg.grounding(res, "example.test", value_spec(nested_runway_schema()))
    assert why and "mixed scalar and record items" in why

    answer = nested_runway_answer()
    answer["runways"][0]["width_ft"] = {"value": 200}
    res = result_res(answer, final_text=nested_runway_page(), full_text="")
    why = sg.grounding(res, "example.test", value_spec(nested_runway_schema()))
    assert why and "flat scalar" in why


def test_plain_scalar_list_field_shape_is_unchanged():
    schema = {"fields": ["airport_name", "runways"], "field_types": {"runways": "list"}}
    answer = {"airport_name": "John F Kennedy International Airport", "runways": ["13R/31L", "4L/22R"]}
    res = result_res(answer, final_text=nested_runway_page(), full_text="")
    assert sg.grounding(res, "example.test", value_spec(schema)) is None

    empty_answer = {"airport_name": "John F Kennedy International Airport", "runways": []}
    res = result_res(empty_answer, final_text=nested_runway_page(), full_text="")
    assert sg.grounding(res, "example.test", value_spec(schema)) is None


def test_solver_grounding_requires_native_boolean_row_value_evidence():
    schema = {"fields": ["name", "in_stock"], "field_types": {"in_stock": "boolean"}}
    res = result_res([{"name": "Alpha", "in_stock": True}], final_text="Alpha status unknown", full_text="")
    why = sg.grounding(res, "example.test", record_spec(schema))
    assert why and "boolean without evidence" in why

    res = result_res([{"name": "Alpha", "in_stock": True}], final_text="Alpha yes", full_text="")
    assert sg.grounding(res, "example.test", record_spec(schema))  # not bound to the in_stock field

    res = result_res([{"name": "Alpha", "in_stock": True}], final_text="Alpha\tIn stock: yes", full_text="")
    assert sg.grounding(res, "example.test", record_spec(schema)) is None


def test_schema_numeric_strings_are_coerced_after_grounding_and_before_verification():
    schema = {"fields": ["price", "count"], "field_types": {"price": "number", "count": "integer"}}
    res = result_res([{"price": "51.77", "count": "1,234"}])
    assert sg.grounding(res, "example.test", record_spec(schema)) is None
    assert res["answer"] == [{"price": 51.77, "count": 1234}]
    verifier_input = sg.observe_text(res)
    assert '"price": 51.77' in verifier_input and '"count": 1234' in verifier_input
    assert isinstance(res["answer"][0]["price"], float)
    assert isinstance(res["answer"][0]["count"], int)


def test_schema_numeric_type_mismatches_are_rejected_after_coercion():
    schema = {"fields": ["price", "count"], "field_types": {"price": "number", "count": "integer"}}
    res = result_res([{"price": "not-a-price", "count": "1.5"}],
                     final_text="not-a-price 1.5", full_text="")
    why = sg.grounding(res, "example.test", record_spec(schema))
    assert why and "schema type number" in why
    assert res["answer"] == [{"price": "not-a-price", "count": "1.5"}]

    res = result_res([{"price": "51.77", "count": "1.5"}], final_text="Price £51.77 Count 1.5")
    why = sg.grounding(res, "example.test", record_spec(schema))
    assert why and "schema type integer" in why


class RecordPages(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/list/page1":
            html = """<html><head><title>Catalogue one</title></head><body><main>
<h1>Catalogue</h1>
<a title="Alpha One Full Title" href="/detail/alpha.html">Alpha ...</a>
<span>Price £51.77</span>
<a id="next" href="/intermediate">Next page</a>
</main></body></html>"""
        elif self.path == "/intermediate":
            html = """<html><head><title>Intermediate</title></head><body><main>
<h1>Intermediate Only Value</h1><a href="/final">Finish</a>
</main></body></html>"""
        elif self.path == "/other":
            html = "<html><body><main><h1>Never visited</h1><p>Other Page Value</p></main></body></html>"
        else:
            html = ("<html><head><title>Final</title></head><body><main><h1>Final page</h1>"
                    "<a title=\"Final Attribute Title\" href=\"/detail/final.html\">Final details</a>"
                    "</main></body></html>")
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def record_server():
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), RecordPages) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        yield SimpleNamespace(base=base, first=base + "/list/page1", intermediate=base + "/intermediate",
                              final=base + "/final", other=base + "/other")
        server.shutdown()
        thread.join()


def write_navigation_script(tmp_path, name, body):
    path = tmp_path / name
    source = RT_SOURCE + "\n\ndef run(page):\n" + indent(dedent(body).strip(), "    ") + "\n"
    path.write_text(source, encoding="utf-8")
    return str(path)


def test_runtime_captures_visited_page_snapshots_used_by_grounding(tmp_path, record_server):
    script = write_navigation_script(tmp_path, "capture_pages.py", f"""
        goto(page, {record_server.first!r})
        goto(page, {record_server.final!r})
        return 'done'
    """)
    res = runtime.run_script(script, start_url=record_server.first)
    assert res["error"] is None
    assert res["visited_urls"] == [record_server.first, record_server.final]
    snapshots = {snap["url"]: snap for snap in res.get("page_snapshots") or []}
    assert record_server.first in snapshots and record_server.final in snapshots
    assert "Alpha One Full Title" in snapshots[record_server.first]["attributes"]
    assert any(href.endswith("/detail/alpha.html") for _text, href in snapshots[record_server.first]["links"])

    res["answer"] = [{"title": "Alpha One Full Title", "url": "../detail/alpha.html", "price": "51.77"}]
    spec = record_spec({"fields": ["title", "url", "price"]})
    host = urlparse(res["final_url"]).netloc
    assert sg.grounding(res, host, spec) is None
    assert "Final Attribute Title" in (res.get("final_attributes") or [])


def test_runtime_click_navigation_captures_the_intermediate_page(tmp_path, record_server):
    script = write_navigation_script(tmp_path, "capture_click_page.py", f"""
        goto(page, {record_server.first!r})
        page.click('#next')
        page.wait_for_load_state('domcontentloaded')
        goto(page, {record_server.final!r})
        return 'done'
    """)
    res = runtime.run_script(script, start_url=record_server.first)
    assert res["error"] is None
    snapshots = {snap["url"]: snap for snap in res.get("page_snapshots") or []}
    assert record_server.intermediate in snapshots
    assert "Intermediate Only Value" in snapshots[record_server.intermediate]["text"]

    res["answer"] = [{"title": "Intermediate Only Value"}]
    spec = record_spec({"fields": ["title"]})
    host = urlparse(res["final_url"]).netloc
    assert sg.grounding(res, host, spec) is None


def test_runtime_grounding_still_rejects_values_from_an_unvisited_localhost_page(tmp_path, record_server):
    script = write_navigation_script(tmp_path, "capture_final_only.py", f"""
        goto(page, {record_server.final!r})
        return 'done'
    """)
    res = runtime.run_script(script, start_url=record_server.first)
    assert res["error"] is None
    res["answer"] = [{"title": "Other Page Value"}]
    spec = record_spec({"fields": ["title"]})
    host = urlparse(res["final_url"]).netloc
    why = sg.grounding(res, host, spec)
    assert why and "not grounded verbatim" in why


def test_declared_list_field_may_be_empty_on_a_row_when_a_sibling_row_has_items():
    schema = {"fields": ["event", "links"], "field_types": {"event": "string", "links": "list"}}
    page = "slalom, women downhill, men four, men"
    records = [{"event": "Slalom, Women", "links": ["Four, Men"]}, {"event": "Downhill, Men", "links": []}]
    assert validate_records_grounding(records, page, schema=schema) is None


def test_declared_list_field_empty_on_every_row_is_still_refused():
    schema = {"fields": ["event", "links"], "field_types": {"event": "string", "links": "list"}}
    page = "slalom, women downhill, men"
    records = [{"event": "Slalom, Women", "links": []}, {"event": "Downhill, Men", "links": []}]
    assert "list must contain" in (validate_records_grounding(records, page, schema=schema) or "")
