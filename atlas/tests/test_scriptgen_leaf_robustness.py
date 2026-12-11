"""Offline leaf-robustness fixtures modeled on recorded Compass failures."""
import http.server
import json
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from atlas import rt, scriptgen as sg  # noqa: E402


def test_nested_table_inside_a_cell_does_not_shift_digest_headers():
    html = (
        "<table><tr><th>A</th><th>B</th><th>C</th></tr>"
        "<tr><td>L</td><td><table><tr><td>inner</td></tr></table></td><td>R</td></tr>"
        "<tr><td>1</td><td>2</td><td>3</td></tr></table>"
    )
    digest = sg._html_page_digest(html, "http://fixture.test/")
    table = digest["tables"][0]
    assert table["headers"] == ["A", "B", "C"]
    assert table["sample_rows"] == [["L", "inner", "R"], ["1", "2", "3"]]
    assert table["row_count"] == 3


def test_empty_table_is_not_a_sample_row_of_empty_strings():
    blank = sg._html_page_digest(
        "<html><body><table><tr><td></td><td></td></tr></table></body></html>",
        "http://fixture.test/")
    assert not (blank or {}).get("tables")

    headed = sg._html_page_digest(
        "<html><body><table><tr><th>Name</th><th>Qty</th></tr>"
        "<tr><td></td><td></td></tr></table></body></html>",
        "http://fixture.test/")
    assert headed["tables"][0]["headers"] == ["Name", "Qty"]
    assert headed["tables"][0]["sample_rows"] == []

    mixed = sg._html_page_digest(
        "<html><body><table><tr><th>Name</th><th>Qty</th></tr>"
        "<tr><td>Ada</td><td></td></tr></table></body></html>",
        "http://fixture.test/")
    assert mixed["tables"][0]["sample_rows"] == [["Ada", ""]]


def test_start_page_digest_exposes_table_kv_and_pre_structure():
    html = """<html><head><title>Fixture</title></head><body>
    <h1>Airport facts</h1>
    <table id="facts"><tr><th>Elevation:</th><td>13 ft. / 4 m</td></tr>
    <tr><th>Runways:</th><td>04R/22L</td></tr></table>
    <dl class="extra"><dt>Variation</dt><dd>13E</dd></dl>
    <table class="headerless"><tr><td>Albania</td><td>Algeria</td></tr>
    <tr><td>Angola</td><td>Argentina</td></tr></table>
    <pre id="catalog">Catalog  Width   Dur.
09511    200     04m57s
09512    126     03m53s</pre>
    </body></html>"""
    digest = sg._html_page_digest(html, "http://fixture.test/")
    facts = digest["tables"][0]
    assert facts["row_count"] == 2
    assert "table#facts" in facts["selector"]
    assert digest["kv_tables"][0]["rows"][0] == ["Elevation:", "13 ft. / 4 m"]
    assert any(row == ["Variation", "13E"] for kv in digest["kv_tables"] for row in kv["rows"])
    assert digest["tables"][1]["row_count"] == 2
    pre = digest["pre_blocks"][0]
    assert pre["lines"][1].startswith("09511    200")
    block = sg._start_page_structure_block(digest, "runway elevation catalog width")
    assert "row count 2" in block
    assert "key/value blocks" in block
    assert "whitespace is significant" in block
    assert "table#facts" in block


def test_repair_observation_includes_current_structure_and_relevant_excerpt():
    res = {
        "final_url": "http://fixture.test/", "final_title": "Fixture", "error": "Missing fact: elevation",
        "answer": None, "final_text": "Airport facts Elevation 13 ft", "final_links": [],
        "final_structure": {
            "headings": [{"text": "Airport facts", "sel": "h1"}],
            "tables": [{"index": 0, "selector": "table#facts", "row_count": 2,
                        "headers": [], "sample_rows": [["Elevation:", "13 ft. / 4 m"]]}],
            "kv_tables": [{"selector": "table#facts", "n_rows": 2,
                           "rows": [["Elevation:", "13 ft. / 4 m"], ["Runways:", "04R/22L"]]}],
            "pre_blocks": [],
        },
    }
    obs = sg._repair_observation_text("What is the airport elevation?", res, "Missing fact: elevation", 2000)
    assert "Current page structure (final DOM):" in obs
    assert "table#facts" in obs
    assert "Failure-relevant DOM excerpt:" in obs
    assert "13 ft. / 4 m" in obs


def test_writer_prompt_teaches_structural_helpers():
    assert "read_table(page, table_index_or_css" in sg.WRITER
    assert "find_label_value(page, label)" in sg.WRITER
    assert "read_pre_lines(page, index_or_css)" in sg.WRITER
    assert "window.__atlasDom.text(value)" in sg.WRITER


@pytest.fixture(scope="module")
def leaf_browser():
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            yield browser
        finally:
            browser.close()


@pytest.fixture
def leaf_fixture_site():
    html = b"""<html><head><title>Leaf fixture</title></head><body>
    <main><h1>Airport and catalog fixture</h1>
    <table id="facts">
      <tr><th>Elevation:</th><td>13 ft. / 4 m</td></tr>
      <tr><th>Runways:</th><td>04R/22L</td></tr>
    </table>
    <h2>Low income economies</h2>
    <table id="income" class="headerless">
      <tr><td>Albania</td><td>Algeria</td><td>Angola</td></tr>
      <tr><td>Argentina</td><td>Armenia</td><td>Austria</td></tr>
    </table>
    <table id="taxonomy">
      <thead><tr><th>Rank</th><th>Scientific Name</th></tr></thead>
      <tbody>
        <tr><td>Kingdom</td><td>Animalia</td></tr>
        <tr><td>Species</td><td>Ailuropoda melanoleuca</td></tr>
      </tbody>
    </table>
    <h2>Season effects</h2>
    <table id="season">
      <thead>
        <tr><th colspan="3">2005 Atlantic hurricane season</th></tr>
        <tr><th>Name</th><th>Damage</th><th>Deaths</th></tr>
      </thead>
      <tbody><tr><td>Katrina</td><td>$125 billion</td><td>1,392</td></tr></tbody>
    </table>
    <pre id="eclipse">Catalog  Width   Dur.
09511    200     04m57s
09512    126     03m53s</pre>
    </main></body></html>"""

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


def test_runtime_dom_helpers_extract_modeled_failure_fixtures(leaf_browser, leaf_fixture_site, monkeypatch):
    monkeypatch.setenv("ATLAS_EFFECT_CLASS", "read_only")
    monkeypatch.setenv("ATLAS_PARAMS", json.dumps({"__atlas_allowed_host": leaf_fixture_site.split("//", 1)[1],
                                                   "__max_external_operations": 0}))

    def run(page):
        page.goto(leaf_fixture_site + "/", wait_until="domcontentloaded")
        elevation = rt.find_label_value(page, "Elevation")
        runways = rt.find_label_value(page, "Runways")
        taxonomy = rt.read_table(page, "table#taxonomy")
        species = [r for r in taxonomy["records"] if r["rank"] == "Species"][0]["scientific_name"]
        income = rt.read_table(page, "table#income")
        assert income["headers"] == []
        assert income["rows"][0] == ["Albania", "Algeria", "Angola"]
        season = rt.read_table(page, "table#season")
        assert season["headers"] == ["Name", "Damage", "Deaths"]
        assert season["rows"][0] == ["2005 Atlantic hurricane season"] * 3
        assert season["rows"][2] == ["Katrina", "$125 billion", "1,392"]
        assert season["records"][0]["damage"] == "$125 billion"
        pre = rt.read_pre_lines(page, "pre#eclipse")
        header, row = pre["lines"][0], pre["lines"][1]
        width = row[header.index("Width"):header.index("Dur.")].strip()
        duration = row[header.index("Dur."):].strip()
        outline = rt.dom_outline(page)
        return {"elevation": elevation, "runways": runways, "species": species,
                "width": width, "duration": duration, "tables": len(outline["tables"])}

    out = rt.run_in_browser(leaf_browser, run)
    assert out["error"] is None
    assert out["answer"] == {"elevation": "13 ft. / 4 m", "runways": "04R/22L",
                             "species": "Ailuropoda melanoleuca", "width": "200",
                             "duration": "04m57s", "tables": 4}
    structure = out.get("final_structure") or {}
    assert any(t.get("selector", "").endswith("table#taxonomy") and t.get("row_count") == 3
               for t in structure.get("tables", []))
    assert any("Elevation:" in row[0] for kv in structure.get("kv_tables", []) for row in kv.get("rows", []))
    assert structure.get("pre_blocks", [{}])[0].get("lines", ["", ""])[1].startswith("09511    200")


def test_unreadable_structured_verdict_retries_with_larger_output_budget(monkeypatch):
    calls = []

    def fake_call(model, system, user, **kw):
        calls.append(kw)
        if len(calls) == 1:
            return {"json": {}, "text": '{"verdict":"fail","answer_fields":{"truncated"', "usd": 0, "latency_s": 0}
        return {"json": {"verdict": "pass"}, "text": '{"verdict":"pass"}', "usd": 0, "latency_s": 0}

    monkeypatch.setattr(sg.llm, "call", fake_call)
    monkeypatch.setattr(sg, "build_verifier_input", lambda *a, **k: "verifier input")
    res = {"answer": {"a": "1"}, "final_text": "a 1", "final_url": "https://x.test/", "final_links": []}
    out = {"errors": []}
    vj = sg._verify({"task": "read fields", "id": "v"}, res, "m", lambda r, what: None, out, "test")
    assert vj["verdict"] == "pass"
    assert [c["max_out"] for c in calls] == [900, 1800]
    assert "unreadable verdict" in out["errors"][0]


def test_final_structure_is_captured_even_when_script_raises(leaf_browser, leaf_fixture_site, monkeypatch):
    monkeypatch.setenv("ATLAS_EFFECT_CLASS", "read_only")
    monkeypatch.setenv("ATLAS_PARAMS", json.dumps({"__atlas_allowed_host": leaf_fixture_site.split("//", 1)[1],
                                                   "__max_external_operations": 0}))

    def run(page):
        page.goto(leaf_fixture_site + "/", wait_until="domcontentloaded")
        raise RuntimeError("Missing fact: elevation")

    out = rt.run_in_browser(leaf_browser, run)
    assert "Missing fact: elevation" in (out["error"] or "")
    assert any(kv.get("rows") for kv in (out.get("final_structure") or {}).get("kv_tables", []))


def test_mapper_digest_includes_table_selectors_row_counts_and_pre_lines(leaf_browser, leaf_fixture_site):
    digest_js = (Path(__file__).resolve().parent.parent / "atlas" / "digest.js").read_text(encoding="utf-8")
    page = leaf_browser.new_page()
    try:
        page.goto(leaf_fixture_site + "/", wait_until="domcontentloaded")
        digest = page.evaluate(digest_js)
    finally:
        page.close()
    taxonomy = next(t for t in digest["tables"] if "taxonomy" in t.get("sel", ""))
    assert taxonomy["row_count"] == 3
    assert taxonomy["headers"] == ["Rank", "Scientific Name"]
    assert digest["pre_blocks"][0]["lines"][1].startswith("09511    200")


def test_compact_mapper_digest_preserves_structure_for_first_writer_shot():
    from atlas import mapper

    digest = mapper._compact_page_digest({
        "title": "Fixture",
        "headings": [{"text": "Income groups", "sel": "h1"}],
        "tables": [{"sel": "table#income", "row_count": 13, "headers": [], "sample_rows": [["Albania", "Algeria"]]}],
        "kv_tables": [{"sel": "table#facts", "n_rows": 2, "rows": [["Elevation:", "13 ft. / 4 m"]]}],
        "item_groups": [{"item_sel": "table#income tr", "count": 13,
                         "table_headers": ["", "", ""],
                         "fields": [{"rel": "td:nth-of-type(1)", "tag": "td", "header": ""}]}],
        "pre_blocks": [{"sel": "pre#catalog", "line_count": 2, "lines": ["Catalog Width", "09511 200"]}],
        "text_preview": "preview",
    })
    assert digest["heading_details"] == [{"text": "Income groups", "sel": "h1"}]
    assert digest["tables"][0]["sel"] == "table#income"
    assert digest["tables"][0]["row_count"] == 13
    assert digest["kv_tables"][0]["sel"] == "table#facts"
    assert digest["item_groups"][0]["item_sel"] == "table#income tr"
    assert digest["pre_blocks"][0]["lines"][1] == "09511 200"
    block = sg._start_page_structure_block(digest, "income elevation catalog")
    assert "table#income" in block and "row count 13" in block
    assert "table#facts" in block and "whitespace is significant" in block
    assert "table#income tr" in block
