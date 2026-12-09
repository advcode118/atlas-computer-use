"""Offline tests for the deterministic table extraction writer."""
from __future__ import annotations

import http.server
import json
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from atlas import contract, det_tables, runtime
from atlas import scriptgen as sg

FIXTURES = Path(__file__).parent / "fixtures" / "tables"


def fixture_html(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8", errors="replace")


def spec_for(task: str, kind: str, fields: list[str], start_url: str, *, types=None, schema_extra=None):
    schema = {"fields": list(fields)}
    if types:
        schema["field_types"] = dict(types)
    schema.update(schema_extra or {})
    return {"task": task, "site": start_url.split("//", 1)[1].split("/", 1)[0],
            "start_url": start_url, "id": "det-table-test", "task_kind": kind,
            "effect_class": "read_only", "output_schema": schema}


NHC_STORMS_TASK = ("Extract every numbered storm row from the storm table, preserving exact storm-name "
                   "capitalization, with storm number, exact type code, maximum winds in kt, and minimum pressure in mb.")
NHC_SUMMARY_TASK = ("Extract the four-digit season and season-summary row values for named storms, hurricanes, "
                    "major hurricanes, ACE, direct deaths, and US damage in millions; use summary rows only.")


def test_formula1_matrix_recognized_and_responsive_driver_code_is_omitted():
    spec = spec_for("Extract every driver standings table row in page order, with driver, team, and points.",
                    "extract_records", ["driver", "team", "points"],
                    "https://www.formula1.com/en/results/2023/drivers",
                    types={"points": "integer"}, schema_extra={"min_items": 3})
    payload = det_tables.table_writer_payload(spec, fixture_html("f1_driver_standings.html"), spec["start_url"])
    assert payload is not None
    assert sg.guard(payload["code"], spec["task"]) is None
    assert "'table_index': 0" in payload["code"]
    assert "'driver': 1" in payload["code"] and "'team': 3" in payload["code"] and "'points': 4" in payload["code"]


def test_nhc_matrix_handles_footnote_headers_and_summary_title_row():
    storm_spec = spec_for(NHC_STORMS_TASK, "extract_records",
                          ["storm_number", "name", "type", "winds_kt", "pressure_mb"],
                          "https://www.nhc.noaa.gov/data/tcr/index.php?season=2005&basin=atl",
                          types={"storm_number": "number", "winds_kt": "number", "pressure_mb": "number"})
    payload = det_tables.table_writer_payload(storm_spec, fixture_html("nhc_2005_tables.html"), storm_spec["start_url"])
    assert payload is not None
    assert "'table_index': 0" in payload["code"]
    assert "'winds_kt': 4" in payload["code"] and "'pressure_mb': 5" in payload["code"]

    summary_spec = spec_for(NHC_SUMMARY_TASK, "extract_value",
                            ["season", "named", "hurricanes", "major", "ace", "direct_deaths", "us_damage_million"],
                            "https://www.nhc.noaa.gov/data/tcr/index.php?season=2005&basin=atl",
                            types={"named": "integer", "hurricanes": "integer", "major": "integer",
                                   "ace": "number", "direct_deaths": "integer", "us_damage_million": "integer"})
    summary = det_tables.table_writer_payload(summary_spec, fixture_html("nhc_2005_tables.html"),
                                              summary_spec["start_url"])
    assert summary is not None
    assert "'mode': 'matrix_first'" in summary["code"]
    assert "'table_index': 1" in summary["code"] and "'header_index': 1" in summary["code"]
    assert "'season': 'year'" in summary["code"]

    totals_spec = spec_for("Read the season summary totals for direct deaths and US damage in millions, returning the displayed total values.",
                           "extract_value", ["direct_deaths_total", "us_damage_million_total"],
                           "https://www.nhc.noaa.gov/data/tcr/index.php?season=2005&basin=atl",
                           types={"direct_deaths_total": "number", "us_damage_million_total": "number"})
    assert det_tables.table_writer_payload(totals_spec, fixture_html("nhc_2005_tables.html"),
                                           totals_spec["start_url"]) is not None


def test_fixed_width_catalog_and_worldbank_cell_groups_are_recognized_conservatively():
    catalog_spec = spec_for("Extract every eclipse catalog row, with calendar date, Saros series number, eclipse type symbol, "
                            "path width text, and central duration token exactly as displayed.",
                            "extract_records", ["date", "saros", "type", "width", "duration"],
                            "https://eclipse.gsfc.nasa.gov/SEcat5/SE2001-2100.html",
                            types={"saros": "integer"}, schema_extra={"min_items": 1})
    payload = det_tables.table_writer_payload(catalog_spec, fixture_html("nasa_solar_catalog.html"),
                                              catalog_spec["start_url"])
    assert payload is not None and "'mode': 'pre_catalog'" in payload["code"]

    # The lunar catalog has no path-width/central-duration columns, so a width request must fall back.
    assert det_tables.table_writer_payload(catalog_spec, fixture_html("nasa_lunar_catalog.html"),
                                           catalog_spec["start_url"]) is None

    wb_spec = spec_for("Extract every non-empty economy cell from the four income and three lending classification tables, "
                       "one record per displayed cell, preserving duplicates.",
                       "extract_records", ["group", "economy"],
                       "https://datahelpdesk.worldbank.org/knowledgebase/articles/906519-world-bank-country-and-lending-groups")
    wb = det_tables.table_writer_payload(wb_spec, fixture_html("worldbank_classification.html"), wb_spec["start_url"])
    assert wb is not None and "'mode': 'cell_groups'" in wb["code"]
    assert "LOW-INCOME ECONOMIES" in wb["code"] and "EAST ASIA AND PACIFIC" not in wb["code"]


def test_airnav_runway_and_fact_shapes_are_recognized():
    runway_spec = spec_for("Extract one compact record per Runway subsection under Runway Information, in document order, "
                           "containing only the slash-form runway designator and its displayed feet length and width as numbers.",
                           "extract_records", ["designator", "length_ft", "width_ft"],
                           "https://www.airnav.com/airport/KJFK",
                           types={"length_ft": "number", "width_ft": "number"}, schema_extra={"min_items": 1})
    payload = det_tables.table_writer_payload(runway_spec, fixture_html("airnav_kjfk_facts_runways.html"),
                                              runway_spec["start_url"])
    assert payload is not None and "'mode': 'runway_rows'" in payload["code"]

    facts_spec = spec_for("Extract only the airport name and the Elevation, ARTCC, FSS, and Attendance values from the airport facts.",
                          "extract_value", ["airport_name", "elevation_text", "artcc", "fss", "attendance"],
                          "https://www.airnav.com/airport/KJFK")
    facts = det_tables.table_writer_payload(facts_spec, fixture_html("airnav_kjfk_facts_runways.html"),
                                            facts_spec["start_url"])
    assert facts is not None and "'mode': 'fact_object'" in facts["code"]

    audit_spec = spec_for("Extract one record per runway subsection under Runway Information, including its exact slash-form "
                          "designator, numeric length and width in feet, the page airport identifier, and airport elevation text.",
                          "extract_records", ["airport_identifier", "runway", "length_ft", "width_ft", "elevation_text"],
                          "https://www.airnav.com/airport/KJFK",
                          types={"length_ft": "number", "width_ft": "number"}, schema_extra={"min_items": 1})
    audit = det_tables.table_writer_payload(audit_spec, fixture_html("airnav_kjfk_facts_runways.html"),
                                            audit_spec["start_url"])
    assert audit is not None and "'mode': 'runway_rows'" in audit["code"]


def test_uncertain_or_wrong_task_shapes_fall_back_to_writer():
    html = fixture_html("nhc_2005_tables.html")
    selective = spec_for("Extract all storm rows for Wilma and Katrina with storm number, name, type, winds and pressure.",
                         "extract_records", ["storm_number", "name", "type", "winds_kt", "pressure_mb"],
                         "https://www.nhc.noaa.gov/data/tcr/index.php?season=2005&basin=atl")
    assert det_tables.table_writer_payload(selective, html, selective["start_url"]) is None

    helipad = spec_for("Extract every subsection under Runway Information, including Helipad H1, as records with designator, length and width.",
                       "extract_records", ["designator", "length_ft", "width_ft"],
                       "https://www.airnav.com/airport/KJFK")
    assert det_tables.table_writer_payload(helipad, fixture_html("airnav_kjfk_facts_runways.html"),
                                           helipad["start_url"]) is None

    object_task = spec_for("Extract airport elevation and every Runway Information subsection.",
                           "extract_value", ["elevation_ft", "runways"], "https://www.airnav.com/airport/KJFK",
                           types={"elevation_ft": "number", "runways": "list"})
    nested = det_tables.table_writer_payload(object_task, fixture_html("airnav_kjfk_facts_runways.html"),
                                             object_task["start_url"])
    assert nested is not None and "'mode': 'airnav_object_runways'" in nested["code"]

    unknown_nested = spec_for("Extract airport elevation and every surrounding noise section.",
                              "extract_value", ["elevation_ft", "noise"], "https://www.airnav.com/airport/KJFK",
                              types={"elevation_ft": "number", "noise": "list"})
    assert det_tables.table_writer_payload(unknown_nested, fixture_html("airnav_kjfk_facts_runways.html"),
                                           unknown_nested["start_url"]) is None


class TableHandler(http.server.BaseHTTPRequestHandler):
    body = b""

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path not in ("/", "/index.html"):
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(self.body)))
        self.end_headers()
        self.wfile.write(self.body)


@pytest.fixture
def table_server():
    class Handler(TableHandler):
        pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        yield SimpleNamespace(handler=Handler, port=server.server_port,
                              url=f"http://127.0.0.1:{server.server_port}")
        server.shutdown()
        thread.join(timeout=2)


RUNTIME_CASES = [
    (
        "f1_driver_standings.html",
        spec_for("Extract every driver standings table row in page order, with driver, team, and points.",
                 "extract_records", ["driver", "team", "points"], "https://www.formula1.com/en/results/2023/drivers",
                 types={"points": "integer"}, schema_extra={"min_items": 3}),
        22, {"driver": "Max Verstappen", "team": "Red Bull Racing Honda RBPT", "points": 575},
    ),
    (
        "f1_race_results.html",
        spec_for("Extract every race results table row with Grand Prix, winner name, and team as displayed.",
                 "extract_records", ["grand_prix", "winner", "team"], "https://www.formula1.com/en/results/2023/races",
                 schema_extra={"min_items": 1}),
        22, {"grand_prix": "Bahrain", "winner": "Max Verstappen", "team": "Red Bull Racing Honda RBPT"},
    ),
    (
        "f1_team_standings.html",
        spec_for("Extract every team standings table row in table order with exact visible team name and points.",
                 "extract_records", ["team", "points"], "https://www.formula1.com/en/results/2023/team",
                 types={"points": "integer"}, schema_extra={"min_items": 1}),
        10, {"team": "Red Bull Racing Honda RBPT", "points": 860},
    ),
    (
        "nhc_2005_tables.html",
        spec_for(NHC_STORMS_TASK, "extract_records", ["storm_number", "name", "type", "winds_kt", "pressure_mb"],
                 "https://www.nhc.noaa.gov/data/tcr/index.php?season=2005&basin=atl",
                 types={"storm_number": "number", "winds_kt": "number", "pressure_mb": "number"}),
        31, {"storm_number": 1, "name": "Arlene", "type": "TS", "winds_kt": 60, "pressure_mb": 989},
    ),
    (
        "nasa_solar_catalog.html",
        spec_for("Extract every eclipse catalog row, with calendar date, Saros series number, eclipse type symbol, "
                 "path width text, and central duration token exactly as displayed.",
                 "extract_records", ["date", "saros", "type", "width", "duration"],
                 "https://eclipse.gsfc.nasa.gov/SEcat5/SE2001-2100.html",
                 types={"saros": "integer"}, schema_extra={"min_items": 1}),
        224, {"date": "2001 Jun 21", "saros": 127, "type": "T", "width": "200", "duration": "04m57s"},
    ),
    (
        "nasa_lunar_catalog.html",
        spec_for("Extract every dated eclipse catalog row, with catalog number, displayed date, year, and the leading letter "
                 "of its eclipse type field as type_code.",
                 "extract_records", ["catalog_number", "date", "year", "type_code"],
                 "https://eclipse.gsfc.nasa.gov/LEcat5/LE2001-2100.html",
                 types={"catalog_number": "number", "year": "number"}, schema_extra={"min_items": 1}),
        228, {"catalog_number": 9651, "date": "2001 Jan 09", "year": 2001, "type_code": "T"},
    ),
    (
        "airnav_kjfk_facts_runways.html",
        spec_for("Extract one compact record per Runway subsection under Runway Information, in document order, "
                 "containing only the slash-form runway designator and its displayed feet length and width as numbers.",
                 "extract_records", ["designator", "length_ft", "width_ft"], "https://www.airnav.com/airport/KJFK",
                 types={"length_ft": "number", "width_ft": "number"}, schema_extra={"min_items": 1}),
        4, {"designator": "13R/31L", "length_ft": 14511, "width_ft": 200},
    ),
    (
        "worldbank_classification.html",
        spec_for("Extract every non-empty economy cell from the four income and three lending classification tables, "
                 "one record per displayed cell, preserving duplicates.",
                 "extract_records", ["group", "economy"],
                 "https://datahelpdesk.worldbank.org/knowledgebase/articles/906519-world-bank-country-and-lending-groups"),
        363, {"group": "LOW-INCOME ECONOMIES ($1,175 OR LESS)", "economy": "Afghanistan"},
    ),
]


def run_generated(spec, payload, base, tmp_path, monkeypatch):
    monkeypatch.setattr(sg, "OUT", tmp_path)
    path = sg.write_file(spec["site"], spec["task"], payload["code"], 1)
    return runtime.run_script(str(path), timeout=30, key=spec["site"], params={},
                              start_url=base, allowed_hosts=[base])


@pytest.mark.parametrize(("fixture", "base_spec", "count", "first"), RUNTIME_CASES)
def test_generated_table_scripts_run_and_return_verbatim_records(fixture, base_spec, count, first,
                                                                 table_server, tmp_path, monkeypatch):
    raw = (FIXTURES / fixture).read_bytes()
    table_server.handler.body = raw
    html = raw.decode("utf-8", errors="replace")
    base = table_server.url + "/"
    spec = dict(base_spec)
    spec["start_url"] = base
    spec["site"] = "127.0.0.1"
    payload = det_tables.table_writer_payload(spec, html, base)
    assert payload is not None

    result = run_generated(spec, payload, base, tmp_path, monkeypatch)
    assert result["error"] is None
    assert len(result["answer"]) == count
    assert result["answer"][0] == first

    page = "\n".join(part for part in (result.get("final_text"), result.get("full_text")) if part)
    why = contract.validate_records_grounding(result["answer"], page, schema=spec["output_schema"],
                                              page_url=base, allowed_host="127.0.0.1")
    assert why is None


def test_rowspan_and_colspan_cells_expand_to_the_visual_grid(table_server, tmp_path, monkeypatch):
    html = b'''<html><body><table>
      <tr><th>Item</th><th>Metric</th><th>Note</th><th>Value</th></tr>
      <tr><td rowspan="2">Alpha</td><td>Length</td><td>exact</td><td>10</td></tr>
      <tr><td>Width</td><td>exact</td><td>20</td></tr>
      <tr><td>Beta</td><td>Total</td><td colspan="2">30 units</td></tr>
    </table></body></html>'''
    table_server.handler.body = html
    base = table_server.url + "/"
    spec = spec_for("Extract every measurement table row with item, metric and value.",
                    "extract_records", ["item", "metric", "value"], base, schema_extra={"min_items": 1})
    spec["site"] = "127.0.0.1"
    payload = det_tables.table_writer_payload(spec, html.decode(), base)
    assert payload is not None
    result = run_generated(spec, payload, base, tmp_path, monkeypatch)
    assert result["error"] is None
    assert result["answer"] == [
        {"item": "Alpha", "metric": "Length", "value": "10"},
        {"item": "Alpha", "metric": "Width", "value": "20"},
        {"item": "Beta", "metric": "Total", "value": "30 units"},
    ]


def test_definition_list_fact_pairs_are_supported(table_server, tmp_path, monkeypatch):
    html = b'''<html><body><dl>
      <dt>Opened:</dt><dd>1954</dd><dt>Operator</dt><dd>City Authority</dd>
    </dl></body></html>'''
    table_server.handler.body = html
    base = table_server.url + "/"
    spec = spec_for("Extract the facility facts values for opened and operator.",
                    "extract_value", ["opened", "operator"], base, types={"opened": "integer"})
    spec["site"] = "127.0.0.1"
    payload = det_tables.table_writer_payload(spec, html.decode(), base)
    assert payload is not None
    result = run_generated(spec, payload, base, tmp_path, monkeypatch)
    assert result["error"] is None
    assert result["answer"] == {"opened": 1954, "operator": "City Authority"}


def test_nhc_summary_script_returns_typed_summary_values(table_server, tmp_path, monkeypatch):
    raw = (FIXTURES / "nhc_2005_tables.html").read_bytes()
    table_server.handler.body = raw
    base = table_server.url + "/"
    spec = spec_for(NHC_SUMMARY_TASK, "extract_value",
                    ["season", "named", "hurricanes", "major", "ace", "direct_deaths", "us_damage_million"], base,
                    types={"named": "integer", "hurricanes": "integer", "major": "integer", "ace": "number",
                           "direct_deaths": "integer", "us_damage_million": "integer"})
    spec["site"] = "127.0.0.1"
    payload = det_tables.table_writer_payload(spec, raw.decode("utf-8", errors="replace"), base)
    assert payload is not None
    result = run_generated(spec, payload, base, tmp_path, monkeypatch)
    assert result["error"] is None
    assert result["answer"] == {"season": "2005", "named": 28, "hurricanes": 15, "major": 7,
                                "ace": 250.1, "direct_deaths": 753, "us_damage_million": 161004}


def test_airnav_fact_object_script_returns_exact_fact_wording(table_server, tmp_path, monkeypatch):
    raw = (FIXTURES / "airnav_kjfk_facts_runways.html").read_bytes()
    table_server.handler.body = raw
    base = table_server.url + "/"
    spec = spec_for("Extract only the airport name and the Elevation, ARTCC, FSS, and Attendance values from the airport facts.",
                    "extract_value", ["airport_name", "elevation_text", "artcc", "fss", "attendance"], base)
    spec["site"] = "127.0.0.1"
    payload = det_tables.table_writer_payload(spec, raw.decode("utf-8", errors="replace"), base)
    assert payload is not None
    result = run_generated(spec, payload, base, tmp_path, monkeypatch)
    assert result["error"] is None
    assert result["answer"] == {
        "airport_name": "John F Kennedy International Airport",
        "elevation_text": "13 ft. / 4.0 m (surveyed)",
        "artcc": "NEW YORK CENTER",
        "fss": "NEW YORK FLIGHT SERVICE STATION",
        "attendance": "CONTINUOUS",
    }


def test_airnav_nested_fact_runway_object_script_returns_typed_rows(table_server, tmp_path, monkeypatch):
    raw = (FIXTURES / "airnav_kjfk_facts_runways.html").read_bytes()
    table_server.handler.body = raw
    base = table_server.url + "/"
    spec = spec_for("Extract airport elevation in feet and every runway in all Runway Information subsections, "
                    "with exact slash-form designator, length and width in feet; include only runway subsections.",
                    "extract_value", ["elevation_ft", "runways"], base,
                    types={"elevation_ft": "number", "runways": "list"},
                    schema_extra={"runways": {
                        "fields": ["designator", "length_ft", "width_ft"],
                        "field_types": {"length_ft": "integer", "width_ft": "integer"},
                    }})
    spec["site"] = "127.0.0.1"
    payload = det_tables.table_writer_payload(spec, raw.decode("utf-8", errors="replace"), base)
    assert payload is not None and "'mode': 'airnav_object_runways'" in payload["code"]
    assert sg.guard(payload["code"], spec["task"]) is None
    result = run_generated(spec, payload, base, tmp_path, monkeypatch)
    assert result["error"] is None
    assert result["answer"] == {
        "elevation_ft": 13,
        "runways": [
            {"designator": "13R/31L", "length_ft": 14511, "width_ft": 200},
            {"designator": "4L/22R", "length_ft": 12079, "width_ft": 200},
            {"designator": "13L/31R", "length_ft": 10000, "width_ft": 200},
            {"designator": "4R/22L", "length_ft": 8400, "width_ft": 200},
        ],
    }
    assert sg.grounding(result, base.split("//", 1)[1].rstrip("/"), contract.StepSpec.from_task(spec)) is None


def test_adw_nested_species_classification_object_script_returns_rank_rows(table_server, tmp_path, monkeypatch):
    raw = (FIXTURES / "adw_panthera_leo.html").read_bytes()
    table_server.handler.body = raw
    base = table_server.url + "/"
    spec = spec_for("Extract the page's exact scientific binomial, lower-case vernacular common name, and every "
                    "rank/value row in its classification table.",
                    "extract_value", ["scientific_name", "common_name", "classification"], base,
                    types={"scientific_name": "string", "common_name": "string", "classification": "list"})
    spec["site"] = "127.0.0.1"
    payload = det_tables.table_writer_payload(spec, raw.decode("utf-8", errors="replace"), base)
    assert payload is not None and "'mode': 'adw_object_classification'" in payload["code"]
    assert sg.guard(payload["code"], spec["task"]) is None
    result = run_generated(spec, payload, base, tmp_path, monkeypatch)
    assert result["error"] is None
    assert result["answer"] == {
        "scientific_name": "Panthera leo",
        "common_name": "lion",
        "classification": [
            {"rank": "Kingdom", "name": "Animalia"},
            {"rank": "Phylum", "name": "Chordata"},
            {"rank": "Subphylum", "name": "Vertebrata"},
            {"rank": "Class", "name": "Mammalia"},
            {"rank": "Order", "name": "Carnivora"},
            {"rank": "Family", "name": "Felidae"},
            {"rank": "Genus", "name": "Panthera"},
            {"rank": "Species", "name": "Panthera leo"},
        ],
    }
    assert sg.grounding(result, base.split("//", 1)[1].rstrip("/"), contract.StepSpec.from_task(spec)) is None


def test_fabricated_record_fails_grounding(table_server, tmp_path, monkeypatch):
    raw = (FIXTURES / "worldbank_classification.html").read_bytes()
    table_server.handler.body = raw
    base = table_server.url + "/"
    spec = spec_for("Extract every non-empty economy cell from the four income and three lending classification tables, "
                    "one record per displayed cell, preserving duplicates.",
                    "extract_records", ["group", "economy"], base)
    spec["site"] = "127.0.0.1"
    payload = det_tables.table_writer_payload(spec, raw.decode("utf-8", errors="replace"), base)
    result = run_generated(spec, payload, base, tmp_path, monkeypatch)
    assert result["error"] is None
    fabricated = [dict(result["answer"][0])]
    fabricated[0]["economy"] = "Narnia"
    page = "\n".join(part for part in (result.get("final_text"), result.get("full_text")) if part)
    why = contract.validate_records_grounding(fabricated, page, schema=spec["output_schema"],
                                              page_url=base, allowed_host="127.0.0.1")
    assert why is not None and "not grounded verbatim" in why


def test_swapped_columns_are_rejected_by_the_record_contract(table_server, tmp_path, monkeypatch):
    raw = (FIXTURES / "nhc_2005_tables.html").read_bytes()
    table_server.handler.body = raw
    base = table_server.url + "/"
    spec = spec_for(NHC_STORMS_TASK, "extract_records", ["storm_number", "name", "type", "winds_kt", "pressure_mb"], base,
                    types={"storm_number": "number", "winds_kt": "number", "pressure_mb": "number"})
    spec["site"] = "127.0.0.1"
    payload = det_tables.table_writer_payload(spec, raw.decode("utf-8", errors="replace"), base)
    result = run_generated(spec, payload, base, tmp_path, monkeypatch)
    assert result["error"] is None
    swapped = [dict(result["answer"][0])]
    swapped[0]["name"], swapped[0]["winds_kt"] = str(swapped[0]["winds_kt"]), swapped[0]["name"]
    contract.coerce_records_schema_types(swapped, spec["output_schema"])
    assert contract.validate_output_contract(swapped, spec["output_schema"]) is not None


def llm_payload(payload):
    return {"json": payload, "text": json.dumps(payload), "usd": 0.0, "latency_s": 0.0}


def run_res(answer, base):
    return {"answer": answer, "final_url": base, "final_text": json.dumps(answer),
            "full_text": json.dumps(answer), "final_title": "Table", "final_links": [],
            "requests": [], "console_errors": [], "evidence": [], "downloads": [], "run_s": 0.01}


def install_solve_fakes(monkeypatch, answer, base):
    calls = {"write": [], "verify": []}

    def fake_llm(model, system, user, **kw):
        if system == sg.WRITER:
            calls["write"].append(user)
            return llm_payload({"shape": "writer fallback", "params": {},
                                "code": "def run(page, params):\n    return []"})
        if system == sg.VERIFIER:
            calls["verify"].append(user)
            return llm_payload({"verdict": "pass", "answer_span": "", "reason": "grounded"})
        raise AssertionError("unexpected llm prompt")

    monkeypatch.setattr(sg.llm, "call", fake_llm)
    monkeypatch.setattr(sg, "OUT", Path(tempfile.mkdtemp()))
    monkeypatch.setattr(sg, "run_script", lambda path, **kw: run_res(answer, base))
    monkeypatch.setattr(sg.store, "get", lambda site: {"site": site, "base_url": base, "version": 1,
                                                       "templates": [], "pages": [], "links": [],
                                                       "connectors": [], "site_actions": []})
    monkeypatch.setattr(sg, "map_context", lambda *a, **k: "map context")
    monkeypatch.setattr(sg.store, "save_shape", lambda *a, **k: "shape-key")
    monkeypatch.setattr(sg.store, "index_task", lambda *a, **k: True)
    return calls


def solve_spec(base):
    return spec_for("Extract every driver standings table row in page order, with driver, team, and points.",
                    "extract_records", ["driver", "team", "points"], base,
                    types={"points": "integer"}, schema_extra={"min_items": 3})


def test_deterministic_table_solve_skips_writer_llm_and_marks_output(monkeypatch):
    base = "http://127.0.0.1:8123/"
    html = fixture_html("f1_driver_standings.html")
    spec = solve_spec(base)
    answer = [{"driver": "Max Verstappen", "team": "Red Bull Racing Honda RBPT", "points": 575},
              {"driver": "Sergio Perez", "team": "Red Bull Racing Honda RBPT", "points": 285},
              {"driver": "Lewis Hamilton", "team": "Mercedes", "points": 234}]
    monkeypatch.setenv("ATLAS_DETERMINISTIC_TABLES", "1")
    monkeypatch.setattr(sg, "_live_listing_html", lambda *a, **k: {"html": html, "final_url": base})
    calls = install_solve_fakes(monkeypatch, answer, base)

    out = sg.solve_script(spec, "model", max_writes=2, reuse=False)
    assert out["det_table"] is True
    assert out["writer_llm_calls"] == 0
    assert calls["write"] == []
    assert calls["verify"]
    assert out["answer"] == answer


def test_tables_flag_off_path_is_unchanged_and_never_previews(monkeypatch):
    base = "http://127.0.0.1:8123/"
    spec = solve_spec(base)
    monkeypatch.setenv("ATLAS_DETERMINISTIC_TABLES", "0")

    def forbidden_preview(*a, **k):
        raise AssertionError("deterministic table preview must be gated")

    monkeypatch.setattr(sg, "_live_listing_html", forbidden_preview)
    calls = install_solve_fakes(monkeypatch, [], base)
    out = sg.solve_script(spec, "model", max_writes=1, reuse=False)
    assert "det_table" not in out
    assert len(calls["write"]) == 1


def test_failed_deterministic_table_attempt_falls_back_to_writer(monkeypatch):
    base = "http://127.0.0.1:8123/"
    html = fixture_html("f1_driver_standings.html")
    spec = solve_spec(base)
    answer = [{"driver": "Max Verstappen", "team": "Red Bull Racing Honda RBPT", "points": 575},
              {"driver": "Sergio Perez", "team": "Red Bull Racing Honda RBPT", "points": 285},
              {"driver": "Lewis Hamilton", "team": "Mercedes", "points": 234}]
    monkeypatch.setenv("ATLAS_DETERMINISTIC_TABLES", "1")
    monkeypatch.setattr(sg, "_live_listing_html", lambda *a, **k: {"html": html, "final_url": base})
    calls = install_solve_fakes(monkeypatch, answer, base)

    results = [run_res([], base), run_res(answer, base)]
    runs = []

    def fake_run_script(path, **kw):
        runs.append(kw)
        return results[len(runs) - 1]

    monkeypatch.setattr(sg, "run_script", fake_run_script)
    out = sg.solve_script(spec, "model", max_writes=1, reuse=False)
    assert len(runs) == 2
    assert len(calls["write"]) == 1
    assert out["writer_llm_calls"] == 1
    assert out["det_table_attempted"] is True
    assert "det_table" not in out


def test_large_scalar_list_fields_scale_without_weakening_per_item_grounding():
    items = [f"item {i:04d}" for i in range(1500)]
    page = " ".join(items)
    notes = []
    why = sg._list_field_grounding_error("items", items, page, {}, notes)
    assert why is None
    fabricated = list(items)
    fabricated[777] = "not on page"
    assert sg._list_field_grounding_error("items", fabricated, page, {}, []) is not None
    too_many = [f"item {i:04d}" for i in range(contract.MAX_RECORDS + 1)]
    assert sg._list_field_grounding_error("items", too_many, page, {}, []) is not None
