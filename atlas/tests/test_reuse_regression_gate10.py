"""Gate v10 reuse regression: single-page documentation tasks whose slot selects a row, column or section.

Shape/exact replays of "VALUE for the swiping option", "description of @async" or "default of upgradeTimeout" end on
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

OPTIONS = b"""<html><head><title>Switcher - UIkit</title></head><body><main>
<h1>Switcher</h1><h2>Component options</h2>
<table><thead><tr><th>Option</th><th>Value</th><th>Default</th><th>Description</th></tr></thead>
<tbody>
<tr><td><code>animation</code></td><td>String</td><td>false</td><td>Space-separated names of animations.</td></tr>
<tr><td><code>swiping</code></td><td>Boolean</td><td>true</td><td>Use swiping.</td></tr>
<tr><td><code>duration</code></td><td>Number</td><td>200</td><td>Animation duration in milliseconds.</td></tr>
</tbody></table></main></body></html>"""

TAGS = b"""<html><head><title>Use JSDoc: Index</title></head><body><main>
<h1>Use JSDoc</h1><h2>Block Tags</h2>
<dl>
<dt><a href="tags-async.html">@async</a></dt><dd>Indicate that a function is asynchronous.</dd>
<dt><a href="tags-generator.html">@generator</a></dt><dd>Indicate that a function is a generator function.</dd>
</dl></main></body></html>"""

SERVER_OPTIONS = b"""<html><head><title>Server options | Socket.IO</title></head><body><main>
<h1>Server options</h1><h2>Engine.IO options</h2>
<h3 id="pingtimeout">pingTimeout</h3><p>Default value: <code>20000</code></p>
<h3 id="upgradetimeout">upgradeTimeout</h3><p>Default value: <code>10000</code></p>
</main></body></html>"""

ATTRIBUTES = b"""<html><head><title>Application Declaration</title></head><body><main>
<h1>Application Declaration</h1><h2>Attributes available</h2>
<h3>General</h3>
<table><thead><tr><th>Field</th><th>Type</th><th>Example</th></tr></thead>
<tbody><tr><td>listen_timeout</td><td>number</td><td>8000</td></tr></tbody></table>
<h3>Control flow</h3>
<table><thead><tr><th>Field</th><th>Type</th><th>Example</th></tr></thead>
<tbody><tr><td>listen_timeout</td><td>number</td><td>3000</td></tr>
<tr><td>kill_timeout</td><td>number</td><td>1600</td></tr></tbody></table>
</main></body></html>"""

DIRECTORY = b"""<html><head><title>Staff directory</title></head><body><main><h1>Staff directory</h1>
<table><thead><tr><th>Name</th><th>Born</th></tr></thead><tbody>
<tr><td>Alice</td><td>1972</td></tr><tr><td>Brian</td><td>1980</td></tr></tbody></table></main></body></html>"""

DIRECTORY_WITHOUT_ALICE = b"""<html><head><title>Staff directory</title></head><body><main><h1>Staff directory</h1>
<table><thead><tr><th>Name</th><th>Born</th></tr></thead><tbody>
<tr><td>Brian</td><td>1980</td></tr></tbody></table></main></body></html>"""

PAGES = {"/switcher": OPTIONS, "/jsdoc": TAGS, "/server-options": SERVER_OPTIONS, "/declaration": ATTRIBUTES,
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
    url = docs_site + "/switcher"
    hit = _hit({"component": "Switcher", "option": "animation", "field": "VALUE"}, url)
    params = {"component": "Switcher", "option": "swiping", "field": "VALUE"}
    task = "In the same UIkit Switcher Component options table, what VALUE is shown for the swiping option?"

    res = _read(browser, monkeypatch, url, _cell("swiping", 1))
    assert res["answer"] == "Boolean"
    assert sg.shape_target_refusal(task, res, hit, params, start_url=url) is None
    paths = {b["slot"]: b["path"] for b in res["identity_evidence"]["bindings"]}
    assert paths["option"] == "row" and paths["field"] == "column"

    # Another row's Value cell (animation's "String") does not carry the swiping row.
    wrong_row = _read(browser, monkeypatch, url, _cell("animation", 1))
    assert "does not reflect current slot" in sg.shape_target_refusal(task, wrong_row, hit, params, start_url=url)
    # The swiping row's Default cell ("true") is not under the VALUE column.
    wrong_column = _read(browser, monkeypatch, url, _cell("swiping", 2))
    assert "'field'" in sg.shape_target_refusal(task, wrong_column, hit, params, start_url=url)


def test_tag_list_dt_dd_group_binds_the_tag(docs_site, browser, monkeypatch):
    url = docs_site + "/jsdoc"
    hit = _hit({"tag": "@generator"}, url)
    task = "In the same JSDoc index Block tags list, what description is shown for @async?"

    def describe(tag):
        def read(page):
            return page.locator("dt", has_text=tag).locator("xpath=following-sibling::dd[1]").inner_text().strip()
        return read

    res = _read(browser, monkeypatch, url, describe("@async"))
    assert res["answer"] == "Indicate that a function is asynchronous."
    assert sg.shape_target_refusal(task, res, hit, {"tag": "@async"}, start_url=url) is None
    assert sg.shape_target_refusal(task.replace("@async", "async"), res, hit, {"tag": "async"}, start_url=url) is None

    wrong = _read(browser, monkeypatch, url, describe("@generator"))
    assert "does not reflect current slot" in sg.shape_target_refusal(task, wrong, hit, {"tag": "@async"},
                                                                      start_url=url)


def test_section_heading_binds_an_option_entry(docs_site, browser, monkeypatch):
    url = docs_site + "/server-options"
    hit = _hit({"option": "pingTimeout"}, url)
    task = "In the same Socket.IO v4 Server options page, what default value is shown for the upgradeTimeout option?"

    def default_after(heading):
        def read(page):
            return page.locator(f"h3:text-is('{heading}') + p code").inner_text().strip()
        return read

    res = _read(browser, monkeypatch, url, default_after("upgradeTimeout"))
    assert res["answer"] == "10000"
    assert sg.shape_target_refusal(task, res, hit, {"option": "upgradeTimeout"}, start_url=url) is None
    assert res["identity_evidence"]["path"] == "section"

    wrong = _read(browser, monkeypatch, url, default_after("pingTimeout"))
    assert "does not reflect current slot" in sg.shape_target_refusal(task, wrong, hit, {"option": "upgradeTimeout"},
                                                                      start_url=url)


def test_section_and_row_slots_must_bind_the_same_answer_cell(docs_site, browser, monkeypatch):
    url = docs_site + "/declaration"
    hit = _hit({"attribute": "kill_timeout", "section": "Control flow"}, url)
    params = {"attribute": "listen_timeout", "section": "Control flow"}
    task = "In the same PM2 Attributes available Control flow table, what example is shown for listen_timeout?"

    def example_in(section):
        def read(page):
            table = page.locator(f"h3:text-is('{section}') + table")
            return table.locator("tr", has_text="listen_timeout").locator("td").nth(2).inner_text().strip()
        return read

    res = _read(browser, monkeypatch, url, example_in("Control flow"))
    assert res["answer"] == "3000"
    assert sg.shape_target_refusal(task, res, hit, params, start_url=url) is None

    # The same attribute row under the General section: the row matches, the section does not.
    wrong = _read(browser, monkeypatch, url, example_in("General"))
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
    url = docs_site + "/switcher"
    res = _read(browser, monkeypatch, url, _cell("swiping", 1))
    res["answer"] = "String"  # e.g. a later rewrite of the answer: the captured contexts describe "Boolean"
    hit = _hit({"option": "animation", "field": "VALUE"}, url)
    assert sg.shape_target_refusal("VALUE for the swiping option", res, hit,
                                   {"option": "swiping", "field": "VALUE"}, start_url=url)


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
    assert ctx == [{"row": "swiping Boolean true Use swiping.", "column": "Value",
                    "sections": ["Component options", "Switcher"]}]
    root = compiled.parse(TAGS.decode())
    dd = [n for n in compiled.walk(root) if n.tag == "dd"][0]
    assert compiled.answer_contexts(root, dd)[0]["row"] == "@async Indicate that a function is asynchronous."
    root = compiled.parse(SERVER_OPTIONS.decode())
    code = [n for n in compiled.walk(root) if n.tag == "code"][1]
    assert compiled.answer_contexts(root, code)[0]["sections"] == ["upgradeTimeout", "Engine.IO options",
                                                                    "Server options"]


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
    ("/switcher", "In the UIkit Switcher Component options table, what VALUE is shown for the swiping option?",
     "{field} for the {option} option in the {component} Component options table",
     {"component": "Switcher", "option": "swiping", "field": "VALUE"}, _cell("swiping", 1), "Boolean"),
    ("/jsdoc", "In the JSDoc index Block tags list, what description is shown for @async?",
     "description of {tag} in the JSDoc index Block tags list", {"tag": "@async"},
     lambda page: page.locator("dt", has_text="@async").locator("xpath=following-sibling::dd[1]").inner_text(),
     "Indicate that a function is asynchronous."),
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
