"""Gate v10 reuse regression, on invented fixtures: single-page tasks whose slot selects a row, column or section.

Shape/exact replays of "VALUE for an option row", "description of a tag entry" or "default of an option section" end on
their start page, so URL/title/heading identity cannot bind the slot. The answer's own DOM context can: the record
row it was read from, its table column header and its outline section headings. These offline localhost fixtures
check that evidence is captured by the real browser reader and that it binds the right cell and refuses the wrong one.
"""
import http.server
import json
import threading

import pytest

from atlas import compiled, rt, store
from atlas import scriptgen as sg

OPTIONS = b"""<html><head><title>Carousel - Widgetkit</title></head><body><main>
<h1>Carousel</h1><h2>Options grid</h2>
<table><thead><tr><th>Option</th><th>Value</th><th>Default</th><th>Description</th></tr></thead>
<tbody>
<tr><td><code>fade</code></td><td>String</td><td>false</td><td>Names of the transitions to play.</td></tr>
<tr><td><code>dragging</code></td><td>Boolean</td><td>true</td><td>Allow dragging slides.</td></tr>
<tr><td><code>speed</code></td><td>Number</td><td>200</td><td>Transition length in ms.</td></tr>
</tbody></table></main></body></html>"""

TAGS = b"""<html><head><title>Docgen: Index</title></head><body><main>
<h1>Docgen</h1><h2>Marker Tags</h2>
<dl>
<dt><a href="tags-deferred.html">@deferred</a></dt><dd>Mark a routine as postponed until idle.</dd>
<dt><a href="tags-iterator.html">@iterator</a></dt><dd>Mark a routine as yielding a sequence.</dd>
</dl></main></body></html>"""

SERVER_OPTIONS = b"""<html><head><title>Relay options | Hubline</title></head><body><main>
<h1>Relay options</h1><h2>Transport options</h2>
<h3 id="heartbeatwindow">heartbeatWindow</h3><p>Default value: <code>20000</code></p>
<h3 id="handshakewindow">handshakeWindow</h3><p>Default value: <code>10000</code></p>
</main></body></html>"""

ATTRIBUTES = b"""<html><head><title>Process Manifest</title></head><body><main>
<h1>Process Manifest</h1><h2>Manifest fields</h2>
<h3>Basics</h3>
<table><thead><tr><th>Field</th><th>Type</th><th>Example</th></tr></thead>
<tbody><tr><td>grace_period</td><td>number</td><td>8000</td></tr></tbody></table>
<h3>Lifecycle</h3>
<table><thead><tr><th>Field</th><th>Type</th><th>Example</th></tr></thead>
<tbody><tr><td>grace_period</td><td>number</td><td>3000</td></tr>
<tr><td>stop_delay</td><td>number</td><td>1600</td></tr></tbody></table>
</main></body></html>"""

DIRECTORY = b"""<html><head><title>Staff directory</title></head><body><main><h1>Staff directory</h1>
<table><thead><tr><th>Name</th><th>Born</th></tr></thead><tbody>
<tr><td>Alice</td><td>1972</td></tr><tr><td>Brian</td><td>1980</td></tr></tbody></table></main></body></html>"""

DIRECTORY_WITHOUT_ALICE = b"""<html><head><title>Staff directory</title></head><body><main><h1>Staff directory</h1>
<table><thead><tr><th>Name</th><th>Born</th></tr></thead><tbody>
<tr><td>Brian</td><td>1980</td></tr></tbody></table></main></body></html>"""

PAGES = {"/carousel": OPTIONS, "/docgen": TAGS, "/relay-options": SERVER_OPTIONS, "/manifest": ATTRIBUTES,
         "/directory": DIRECTORY, "/directory-changed": DIRECTORY_WITHOUT_ALICE}


@pytest.fixture(scope="module")
def docs_site():
    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            body = PAGES.get(self.path.split("?")[0], b"<html><body>missing</body></html>")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture(scope="module")
def browser():
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        try:
            yield b
        finally:
            b.close()


def _read(browser, monkeypatch, url, read):
    """One real rt.run_in_browser read of ``url``: ``read(page)`` returns the answer, as a model script would."""
    monkeypatch.setenv("ATLAS_EFFECT_CLASS", "read_only")
    monkeypatch.setenv("ATLAS_PARAMS", json.dumps({"__atlas_allowed_host": url.split("//", 1)[1].split("/")[0],
                                                   "__max_external_operations": 0}))

    def run(page):
        page.goto(url)
        return read(page)
    res = rt.run_in_browser(browser, run)
    assert res.get("error") is None, res.get("error")
    return res


def _cell(row_text, column):
    def read(page):
        row = page.locator("tr", has_text=row_text).first
        return row.locator("td").nth(column).inner_text().strip()
    return read


def _hit(slots, final_url):
    return {"key": "shape", "slots": dict(slots), "fixed": {}, "answer_sig": {"_final_url": final_url, "fix": {}}}


def test_options_table_row_and_column_selector_bind_the_read_cell(docs_site, browser, monkeypatch):
    url = docs_site + "/carousel"
    hit = _hit({"component": "Carousel", "option": "fade", "field": "VALUE"}, url)
    params = {"component": "Carousel", "option": "dragging", "field": "VALUE"}
    task = "Which VALUE does the Widgetkit Carousel options grid list for dragging?"

    res = _read(browser, monkeypatch, url, _cell("dragging", 1))
    assert res["answer"] == "Boolean"
    assert sg.shape_target_refusal(task, res, hit, params, start_url=url) is None
    paths = {b["slot"]: b["path"] for b in res["identity_evidence"]["bindings"]}
    assert paths["option"] == "row" and paths["field"] == "column"

    # Another row's Value cell (fade's "String") does not carry the dragging row.
    wrong_row = _read(browser, monkeypatch, url, _cell("fade", 1))
    assert "does not reflect current slot" in sg.shape_target_refusal(task, wrong_row, hit, params, start_url=url)
    # The dragging row's Default cell ("true") is not under the VALUE column.
    wrong_column = _read(browser, monkeypatch, url, _cell("dragging", 2))
    assert "'field'" in sg.shape_target_refusal(task, wrong_column, hit, params, start_url=url)


def test_tag_list_dt_dd_group_binds_the_tag(docs_site, browser, monkeypatch):
    url = docs_site + "/docgen"
    hit = _hit({"tag": "@iterator"}, url)
    task = "Docgen marker reference: how is @deferred described?"

    def describe(tag):
        def read(page):
            return page.locator("dt", has_text=tag).locator("xpath=following-sibling::dd[1]").inner_text().strip()
        return read

    res = _read(browser, monkeypatch, url, describe("@deferred"))
    assert res["answer"] == "Mark a routine as postponed until idle."
    assert sg.shape_target_refusal(task, res, hit, {"tag": "@deferred"}, start_url=url) is None
    assert sg.shape_target_refusal(task.replace("@deferred", "deferred"), res, hit, {"tag": "deferred"}, start_url=url) is None

    wrong = _read(browser, monkeypatch, url, describe("@iterator"))
    assert "does not reflect current slot" in sg.shape_target_refusal(task, wrong, hit, {"tag": "@deferred"},
                                                                      start_url=url)


def test_section_heading_binds_an_option_entry(docs_site, browser, monkeypatch):
    url = docs_site + "/relay-options"
    hit = _hit({"option": "heartbeatWindow"}, url)
    task = "Hubline relay: what does handshakeWindow default to?"

    def default_after(heading):
        def read(page):
            return page.locator(f"h3:text-is('{heading}') + p code").inner_text().strip()
        return read

    res = _read(browser, monkeypatch, url, default_after("handshakeWindow"))
    assert res["answer"] == "10000"
    assert sg.shape_target_refusal(task, res, hit, {"option": "handshakeWindow"}, start_url=url) is None
    assert res["identity_evidence"]["path"] == "section"

    wrong = _read(browser, monkeypatch, url, default_after("heartbeatWindow"))
    assert "does not reflect current slot" in sg.shape_target_refusal(task, wrong, hit, {"option": "handshakeWindow"},
                                                                      start_url=url)


def test_section_and_row_slots_must_bind_the_same_answer_cell(docs_site, browser, monkeypatch):
    url = docs_site + "/manifest"
    hit = _hit({"attribute": "stop_delay", "section": "Lifecycle"}, url)
    params = {"attribute": "grace_period", "section": "Lifecycle"}
    task = "Process manifest, Lifecycle fields: sample for grace_period?"

    def example_in(section):
        def read(page):
            table = page.locator(f"h3:text-is('{section}') + table")
            return table.locator("tr", has_text="grace_period").locator("td").nth(2).inner_text().strip()
        return read

    res = _read(browser, monkeypatch, url, example_in("Lifecycle"))
    assert res["answer"] == "3000"
    assert sg.shape_target_refusal(task, res, hit, params, start_url=url) is None

    # The same attribute row under the Basics section: the row matches, the section does not.
    wrong = _read(browser, monkeypatch, url, example_in("Basics"))
    assert wrong["answer"] == "8000"
    assert "'section'" in sg.shape_target_refusal(task, wrong, hit, params, start_url=url)


def test_shared_directory_wrong_person_is_still_refused(docs_site, browser, monkeypatch):
    url = docs_site + "/directory"
    hit = _hit({"person": "Alice"}, url)
    task = "When was Alice born?"
    ok = _read(browser, monkeypatch, url, _cell("Alice", 1))
    assert ok["answer"] == "1972"
    assert sg.shape_target_refusal(task, ok, hit, {"person": "Alice"}, start_url=url) is None

    # Alice removed: a script that reads "the first row" now returns Brian's year.
    changed = docs_site + "/directory-changed"
    moved = _read(browser, monkeypatch, changed, lambda page: page.locator("tbody tr td").nth(1).inner_text())
    assert moved["answer"] == "1980"
    why = sg.shape_target_refusal(task, moved, _hit({"person": "Alice"}, changed), {"person": "Alice"},
                                  start_url=changed)
    assert why and "does not reflect current slot 'person'" in why


def test_contexts_for_another_answer_text_are_not_evidence(docs_site, browser, monkeypatch):
    url = docs_site + "/carousel"
    res = _read(browser, monkeypatch, url, _cell("dragging", 1))
    res["answer"] = "String"  # e.g. a later rewrite of the answer: the captured contexts describe "Boolean"
    hit = _hit({"option": "fade", "field": "VALUE"}, url)
    assert sg.shape_target_refusal("VALUE for the dragging option", res, hit,
                                   {"option": "dragging", "field": "VALUE"}, start_url=url)


def test_answer_that_spells_the_slot_is_not_its_own_row_identity():
    res = {"answer": "Alice", "final_url": "https://d.test/", "final_text": "Directory\nAlice 1972",
           "final_title": "Directory", "final_primary_heading": "Directory",
           "final_answer_contexts": {"answer": "Alice", "contexts": [{"row": "Alice 1972", "column": "Name",
                                                                       "sections": []}]}}
    assert sg.shape_target_refusal("Who is Alice?", res, _hit({"person": "Bob"}, "https://d.test/"),
                                   {"person": "Alice"}, start_url="https://d.test/")


def test_heading_or_header_that_only_mentions_the_slot_does_not_bind_it():
    def res(sections, column=""):
        return {"answer": "1980", "final_url": "https://d.test/", "final_text": "Team\nBob 1980",
                "final_title": "Team", "final_primary_heading": "Team",
                "final_answer_contexts": {"answer": "1980", "contexts": [
                    {"row": "Bob 1980", "column": column, "sections": sections}]}}
    hit = _hit({"person": "Carol"}, "https://d.test/")
    assert sg.shape_target_refusal("When was Alice born?", res(["Alice's reports", "Team"]), hit,
                                   {"person": "Alice"}, start_url="https://d.test/")
    assert sg.shape_target_refusal("When was Alice born?", res([], column="Born (Alice's team)"), hit,
                                   {"person": "Alice"}, start_url="https://d.test/")
    # Hash-link and zero-width decorations on a heading that IS the value still bind it.
    assert sg.shape_target_refusal("When was Alice born?", res(["Alice#", "Team"]), hit, {"person": "Alice"},
                                   start_url="https://d.test/") is None
    assert sg.shape_target_refusal("When was Alice born?", res(["Alice​", "Team"]), hit, {"person": "Alice"},
                                   start_url="https://d.test/") is None


def test_compiled_replay_reports_the_same_answer_contexts():
    root = compiled.parse(OPTIONS.decode())
    cell = [n for n in compiled.walk(root) if n.tag == "td" and compiled.norm(compiled.text_of(n)) == "Boolean"][0]
    ctx = compiled.answer_contexts(root, cell)
    assert ctx == [{"row": "dragging Boolean true Allow dragging slides.", "column": "Value",
                    "sections": ["Options grid", "Carousel"]}]
    root = compiled.parse(TAGS.decode())
    dd = [n for n in compiled.walk(root) if n.tag == "dd"][0]
    assert compiled.answer_contexts(root, dd)[0]["row"] == "@deferred Mark a routine as postponed until idle."
    root = compiled.parse(SERVER_OPTIONS.decode())
    code = [n for n in compiled.walk(root) if n.tag == "code"][1]
    assert compiled.answer_contexts(root, code)[0]["sections"] == ["handshakeWindow", "Transport options",
                                                                    "Relay options"]


# --- end-to-end single-page exact repeat (zero model calls) ---

def _world(monkeypatch, tmp_path, base):
    site = base.split("//", 1)[1]
    monkeypatch.setenv("ATLAS_HTTP", "0")
    monkeypatch.setenv("ATLAS_SPEC", "0")
    monkeypatch.setattr(store, "DB", tmp_path / "store.db")
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setattr(store, "SCRIPT_CACHE", tmp_path / "script-cache")
    monkeypatch.setattr(sg, "OUT", tmp_path / "generated")
    c = store.conn()
    c.execute("INSERT INTO active VALUES (?, 1, 'now', 'test')", (site,))
    c.commit()
    c.close()
    monkeypatch.setattr(store, "get", lambda s, v=None: {
        "site": s, "base_url": base + "/", "version": 1, "templates": [], "pages": [], "links": [],
        "connectors": [], "site_actions": []})
    monkeypatch.setattr(sg, "map_context", lambda *a, **k: "docs map")
    monkeypatch.setattr(sg.drift, "PATCH_ON", lambda: False)
    return site


def _exact_entry(tmp_path, site, url, task, shape, slots):
    script = tmp_path / "shape.py"
    script.write_text("def run(page, params):\n    return params\n", encoding="utf-8")
    sig = {"_final_url": url, "fix": {}}
    key = store.save_shape(site, shape, None, slots, str(script), sig, task)
    assert key
    store.index_task(site, task, key, slots, sig)
    return key


@pytest.mark.parametrize("page,task,shape,slots,read,answer", [
    ("/carousel", "Which VALUE does the Widgetkit Carousel options grid list for dragging?",
     "{field} listed for {option} in the {component} options grid",
     {"component": "Carousel", "option": "dragging", "field": "VALUE"}, _cell("dragging", 1), "Boolean"),
    ("/docgen", "Docgen marker reference: how is @deferred described?",
     "Docgen marker reference description for {tag}", {"tag": "@deferred"},
     lambda page: page.locator("dt", has_text="@deferred").locator("xpath=following-sibling::dd[1]").inner_text(),
     "Mark a routine as postponed until idle."),
])
def test_single_page_exact_repeat_is_zero_call(docs_site, browser, monkeypatch, tmp_path, page, task, shape, slots,
                                               read, answer):
    url = docs_site + page
    site = _world(monkeypatch, tmp_path, docs_site)
    _exact_entry(tmp_path, site, url, task, shape, slots)
    res = _read(browser, monkeypatch, url, read)
    monkeypatch.setattr(sg, "execute", lambda *a, **k: json.loads(json.dumps(res)))
    monkeypatch.setattr(sg.llm, "call", lambda *a, **k: pytest.fail("single-page exact repeat must be zero-call"))
    out = sg.solve_script({"id": "x", "site": site, "start_url": url, "task": task}, "model", reuse=True,
                          legacy=False)
    assert out["verified"] is True and out["reuse"] == "exact" and out["llm_calls"] == 0, out["errors"]
    assert out["answer"] == answer


def test_single_page_exact_repeat_after_the_entity_left_is_refused(docs_site, browser, monkeypatch, tmp_path):
    url = docs_site + "/directory"
    task = "In the staff directory, when was Alice born?"
    site = _world(monkeypatch, tmp_path, docs_site)
    _exact_entry(tmp_path, site, url, task, "when was {person} born in the staff directory", {"person": "Alice"})
    moved = _read(browser, monkeypatch, docs_site + "/directory-changed",
                  lambda page: page.locator("tbody tr td").nth(1).inner_text())
    moved["final_url"] = url  # the same directory URL, now without Alice
    monkeypatch.setattr(sg, "execute", lambda *a, **k: json.loads(json.dumps(moved)))
    monkeypatch.setattr(sg.llm, "call", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no model in test")))
    out = sg.solve_script({"id": "x", "site": site, "start_url": url, "task": task}, "model", reuse=True,
                          legacy=False, max_writes=0)
    assert out.get("reuse") != "exact" and out.get("verified") is not True
    assert any("exact replay refused" in e and "'person'" in e for e in out["errors"]), out["errors"]
