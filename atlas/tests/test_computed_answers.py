"""Computed answers grounded in runtime-verified evidence. Local HTTP fixtures only; no model spend."""
import copy
import http.server
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from textwrap import dedent, indent
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from atlas import rt as rt_impl
from atlas import scriptgen as sg
from atlas import store

ATLAS = Path(__file__).resolve().parents[1]

CHEAP_BOOKS = [
    ("Mystery of the Vale", "£10.00"),
    ("Murder at Midnight", "£12.00"),
    ("The Silent Clue", "£15.00"),
    ("A Secret in Scarlet", "£18.00"),
]
PARTS = [("Gasket", "£10.00"), ("Washer", "£20.00"), ("Bracket", "£30.00")]


class ComputedHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_html(self, html, status=200):
        body = html.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/inventory":
            rows = "".join(
                f'<div class="cheap-item"><span class="title">{title}</span> <span class="price">{price}</span></div>'
                for title, price in CHEAP_BOOKS[: self.server.state["cheap_items"]]
            )
            html = f"<html><body><main><h1>Bargain mysteries</h1>{rows}</main></body></html>"
        elif path == "/sum":
            rows = "".join(
                f'<div class="price-row"><span class="part">{part}</span> <span class="price">{price}</span></div>'
                for part, price in PARTS
            )
            html = f"<html><body><main><h1>Parts table</h1>{rows}</main></body></html>"
        elif path == "/item/a":
            html = '<html><body><main><h1>Item A</h1><div id="price">£25.00</div></main></body></html>'
        elif path == "/item/b":
            html = '<html><body><main><h1>Item B</h1><div id="price">£12.50</div></main></body></html>'
        elif path == "/login":
            html = ('<html><body><main><h1>Sign in to continue</h1>'
                    '<input type="password" name="password"></main></body></html>')
        elif path == "/session/new":
            html = '<html><body><main><h1>Session sign-in</h1></main></body></html>'
        elif path == "/boundary100":
            html = '<html><body><main><h1>Boundary</h1><div id="n">100</div></main></body></html>'
        elif path == "/boundary-negative":
            html = '<html><body><main><h1>Boundary</h1><div id="n">-25</div></main></body></html>'
        elif path == "/boundarythousands":
            html = '<html><body><main><h1>Boundary</h1><div id="n">1,234</div></main></body></html>'
        elif path == "/boundarysignedthousands":
            html = '<html><body><main><h1>Boundary</h1><div id="n">-$1,234.50</div></main></body></html>'
        elif path == "/boundarytotal":
            html = '<html><body><main><h1>Boundary</h1><div id="n">Total 1,234</div></main></body></html>'
        elif path == "/boundarysignedone":
            html = '<html><body><main><h1>Boundary</h1><div id="n">-1,234</div></main></body></html>'
        elif path == "/boundaryunicodenegative":
            html = '<html><body><main><h1>Boundary</h1><div id="n">−25</div></main></body></html>'
        elif path == "/boundaryendashnegative":
            html = '<html><body><main><h1>Boundary</h1><div id="n">–25</div></main></body></html>'
        elif path == "/boundarysignedcurrency":
            html = '<html><body><main><h1>Boundary</h1><div id="n">−$25</div></main></body></html>'
        elif path == "/mutabletotal":
            html = '<html><body><main><h1>Mutable total</h1><div class="total">Total $10.00</div></main></body></html>'
        elif path == "/mutableappend":
            html = '<html><body><main><h1>Mutable rows</h1><div class="price">$10.00</div></main></body></html>'
        elif path == "/overlap":
            html = '<html><body><main><h1>Overlap</h1><div class="total">Total $10.00</div></main></body></html>'
        elif path == "/dollartwice":
            html = ('<html><body><main><h1>Twice</h1><div class="price">$10.00</div>'
                    '<div class="price">$10.00</div></main></body></html>')
        elif path == "/results":
            html = '<html><body><main><h1>Results ready</h1><p>Ordinary results page.</p></main></body></html>'
        elif path == "/once":
            html = '<html><body><main><h1>Once</h1><div class="price">£10.00</div></main></body></html>'
        elif path == "/headingonce":
            html = '<html><body><main><h1>£10.00</h1><p>Only one heading price.</p></main></body></html>'
        elif path == "/twice":
            html = ('<html><body><main><h1>Twice</h1><div class="price">£10.00</div>'
                    '<div class="price">£10.00</div></main></body></html>')
        else:
            html = "missing"
            self.send_html(html, 404)
            return
        self.send_html(html)


@pytest.fixture
def computed_server():
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), ComputedHandler) as server:
        server.state = {"cheap_items": 3}
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        yield SimpleNamespace(url=f"http://127.0.0.1:{server.server_port}", state=server.state)
        server.shutdown()
        thread.join()


@pytest.fixture(autouse=True)
def generated_out(tmp_path, monkeypatch):
    monkeypatch.setattr(sg, "OUT", tmp_path / "generated")


def run_body(computed_server, body, task="computed fixture task"):
    """Write exactly as a model write is written, then execute it through the production script path."""
    site = urlsplit(computed_server.url).netloc
    code = "def run(page, params):\n" + indent(dedent(body).strip(), "    ") + "\n"
    sg.guard(code, task)
    path = sg.write_file(site, task, code, 1)
    return sg.execute(path, key=site, timeout=45), site


def activate_store(tmp_path, monkeypatch, computed_server):
    site = urlsplit(computed_server.url).netloc
    monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setenv("ATLAS_HTTP", "1")  # computed/evidence runs must refuse compilation and stay on live replay
    monkeypatch.setenv("ATLAS_PATCH", "0")
    monkeypatch.setenv("ATLAS_INTENT", "0")
    monkeypatch.delenv("ATLAS_LOOK", raising=False)
    m = {"site": site, "base_url": computed_server.url, "version": 1, "templates": [], "connectors": [],
         "site_actions": [], "pages": [], "links": []}
    monkeypatch.setattr(store, "get", lambda key: m)
    monkeypatch.setattr(sg, "map_context", lambda *a: "MAP")
    c = store.conn()
    c.execute("INSERT INTO active VALUES (?, 1, 'now', 'test')", (site,))
    c.commit()
    return site


SUM_BODY = """
goto(page, 'ATLAS_SUM_URL')
rows = page.locator('.price-row')
indices = []
for i in range(rows.count()):
    quote = rows.nth(i).inner_text()
    indices.append(record_evidence(page, 'price row ' + str(i), quote))
return computed_answer('sum', indices, unit='£')
"""


def test_count_answer_grounded_and_replays_zero_calls(tmp_path, monkeypatch, computed_server):
    site = activate_store(tmp_path, monkeypatch, computed_server)
    calls = []

    def fake_llm(model, system, user, **kw):
        if system == sg.WRITER:
            calls.append("write")
            code = f"""def run(page, params):
    goto(page, {computed_server.url + '/inventory'!r})
    rows = page.locator('.cheap-item')
    indices = []
    for i in range(rows.count()):
        quote = rows.nth(i).inner_text()
        indices.append(record_evidence(page, 'cheap mystery book', quote))
    return computed_answer('count', indices)
"""
            j = {"shape": "count of cheap mystery books", "params": {}, "code": code}
        elif system == sg.VERIFIER:
            calls.append("verify")
            assert "Recorded evidence" in user
            assert "Deterministic computation" in user
            j = {"verdict": "pass", "answer_span": ""}
        else:
            raise AssertionError(f"unexpected model prompt: {system[:40]}")
        return {"json": j, "text": "", "usd": 0.0, "latency_s": 0.01}

    monkeypatch.setattr(sg.llm, "call", fake_llm)
    task = {"id": "count", "site": site, "start_url": computed_server.url + "/inventory",
            "task": "How many cheap mystery books are listed?"}

    first = sg.solve_script(task, "fake", reuse=True)
    assert first["verified"] and first["answer"] == "3" and calls == ["write", "verify"]
    assert len(first["last_run"]["evidence"]) == 3
    assert first["last_run"]["computation"]["op"] == "count"
    indexed = store.indexed_task(site, task["task"], start_url=task["start_url"])
    assert indexed["answer_sig"]["computation_op"] == "count"
    assert indexed["answer_sig"]["requires_evidence"] is True
    assert "3" not in first["last_run"]["final_text"]

    computed_server.state["cheap_items"] = 4
    calls.clear()
    again = sg.solve_script(task, "fake", reuse=True)
    assert again["reuse"] == "exact" and again["verified"]
    assert again["llm_calls"] == 0 and calls == []
    assert again["answer"] == "4"
    assert len(again["last_run"]["evidence"]) == 4
    assert again["last_run"]["computation"]["formatted"] == "4"
    assert not again["errors"]
    assert not store.compiled_for(site, task["task"])  # live recomputation, not stale HTTP replay


def test_sum_and_avg_from_grounded_quotes(computed_server):
    body = dedent(SUM_BODY).replace("ATLAS_SUM_URL", computed_server.url + "/sum")
    total, site = run_body(computed_server, body, "sum the parts prices")
    assert total["error"] is None
    assert total["answer"] == "£60.00"
    assert "£60.00" not in total["final_text"]
    assert total["computation"]["computed_value"] == "60"
    assert sg.grounding(total, site) is None

    average, _ = run_body(computed_server, body.replace("'sum'", "'avg'"), "average the parts prices")
    assert average["error"] is None
    assert average["answer"] == "£20.00"
    assert average["computation"]["op"] == "avg"
    assert sg.grounding(average, site) is None


def test_multipage_price_comparison_grounded(computed_server):
    body = f"""
    goto(page, {computed_server.url + '/item/a'!r})
    price_a = read_field(page, '#price')
    a = record_evidence(page, 'Item A', price_a)
    goto(page, {computed_server.url + '/item/b'!r})
    price_b = read_field(page, '#price')
    b = record_evidence(page, 'Item B', price_b)
    return computed_answer('compare', [a, b], unit='£')
    """
    result, site = run_body(computed_server, body, "compare item prices")
    assert result["error"] is None
    assert result["answer"] == "Item B is lower than Item A by £12.50"
    assert result["answer"] not in result["final_text"]
    assert "£25.00" not in result["final_text"]
    assert [e["url"].rsplit("/", 1)[-1] for e in result["evidence"]] == ["a", "b"]
    assert sg.grounding(result, site) is None

    shown = sg.observe_text(result)
    assert "Recorded evidence" in shown and "Deterministic computation" in shown
    assert "Item A" in shown and "£25.00" in shown and "£12.50" in shown

    evidence_only = copy.deepcopy(result)
    evidence_only.pop("computation")
    evidence_only["answer"] = "£25.00"  # a verbatim quote from the first page, not the final page
    assert sg.grounding(evidence_only, site) is None


def test_fabricated_evidence_rejected_fail_closed(computed_server):
    fabricated, _ = run_body(computed_server, f"""
    goto(page, {computed_server.url + '/sum'!r})
    i = record_evidence(page, 'imaginary price', '£999.00')
    return computed_answer('sum', [i], unit='£')
    """, "fabricate a price")
    assert fabricated["answer"] is None
    assert "EVIDENCE_NOT_ON_PAGE" in fabricated["error"]
    assert "computation" not in fabricated

    login, _ = run_body(computed_server, f"""
    goto(page, {computed_server.url + '/login'!r})
    i = record_evidence(page, 'login text', 'Sign in to continue')
    return computed_answer('count', [i])
    """, "record evidence on a login page")
    assert login["answer"] is None
    assert "EVIDENCE_LOGIN_PAGE" in login["error"]


def test_tampered_computation_or_ungrounded_number_rejected(computed_server):
    body = dedent(SUM_BODY).replace("ATLAS_SUM_URL", computed_server.url + "/sum")
    result, site = run_body(computed_server, body, "sum the parts prices")
    assert sg.grounding(result, site) is None

    changed_answer = copy.deepcopy(result)
    changed_answer["answer"] = "£61.00"
    assert "computation" in sg.grounding(changed_answer, site)

    changed_formatted = copy.deepcopy(result)
    changed_formatted["computation"]["formatted"] = "£61.00"
    assert sg.grounding(changed_formatted, site)

    changed_quote = copy.deepcopy(result)
    changed_quote["evidence"][0]["quote"] = "Gasket £11.00"
    assert sg.grounding(changed_quote, site)

    offsite_evidence = copy.deepcopy(result)
    offsite_evidence["evidence"][0]["url"] = "https://evil.example.test/sum"
    assert "evidence" in sg.grounding(offsite_evidence, site)

    missing_evidence = copy.deepcopy(result)
    missing_evidence["evidence"] = []
    assert sg.grounding(missing_evidence, site)

    plain = {"answer": "£60.00", "error": None, "final_url": result["final_url"],
             "final_text": result["final_text"]}
    assert "not verbatim" in sg.grounding(plain, site)


def test_fake_page_object_cannot_mint_evidence(computed_server):
    result, _ = run_body(computed_server, f"""
    goto(page, {computed_server.url + '/sum'!r})
    class FakePage:
        pass
    record_evidence(FakePage(), 'fake row', 'Gasket £10.00')
    """, "mint evidence with a fake page")
    assert result["answer"] is None
    assert "UNTRUSTED_PAGE_OBJECT" in result["error"]
    assert "evidence" not in result


def test_format_string_and_unit_injection_rejected(computed_server):
    result, _ = run_body(computed_server, f"""
    goto(page, {computed_server.url + '/sum'!r})
    quote = page.locator('.price-row').first.inner_text()
    i = record_evidence(page, 'price row', quote)
    return computed_answer('sum', [i], format_str='{{precision}}')
    """, "format a computed answer arbitrarily")
    assert result["answer"] is None
    assert "format_str" in result["error"]

    entries = [{"label": "price", "quote": "£25.00"}]
    with pytest.raises(ValueError, match="COMPUTATION_UNIT_INVALID"):
        rt_impl._compute_operation("sum", entries, unit="Total 100")
    with pytest.raises(ValueError, match="COMPUTATION_UNIT_INVALID"):
        rt_impl._compute_operation("sum", entries, unit="{precision}")


def test_unverified_labels_never_reach_min_max_or_compare_answers():
    low = {"label": "Total 100", "quote": "£12.50", "label_verified": False}
    high = {"label": "injected higher", "quote": "£25.00", "label_verified": True}
    assert rt_impl._compute_operation("min", [low], unit="£")[0] == "£12.50"
    compared = rt_impl._compute_operation("compare", [high, low], unit="£")[0]
    assert "Total 100" not in compared
    assert compared == "£12.50 is lower than injected higher by £12.50"


def test_numeric_quote_boundaries_are_enforced(computed_server):
    cases = (
        ("/boundary100", "1"),
        ("/boundary-negative", "25"),
        ("/boundarythousands", "1"),
        ("/boundarysignedthousands", "1,234.50"),
        ("/boundarytotal", "Total 1"),
        ("/boundarysignedone", "-1"),
        ("/boundaryunicodenegative", "25"),
        ("/boundaryendashnegative", "25"),
        ("/boundarysignedcurrency", "25"),
        ("/boundarysignedcurrency", "$25"),
    )
    for path, quote in cases:
        result, _ = run_body(computed_server, f"""
        goto(page, {computed_server.url + path!r})
        record_evidence(page, 'boundary', {quote!r})
        """, "evidence a numeric substring")
        assert result["answer"] is None
        assert "EVIDENCE_NOT_ON_PAGE" in result["error"]


def test_evidence_occurrence_count_prevents_double_counting_but_allows_real_rows(computed_server):
    once, _ = run_body(computed_server, f"""
    goto(page, {computed_server.url + '/once'!r})
    quote = page.locator('.price').inner_text()
    a = record_evidence(page, 'price', quote)
    b = record_evidence(page, 'price again', quote)
    return computed_answer('sum', [a, b], unit='£')
    """, "double count one price")
    assert once["answer"] is None
    assert "EVIDENCE_OCCURRENCE_EXHAUSTED" in once["error"]

    heading_double, _ = run_body(computed_server, f"""
    goto(page, {computed_server.url + '/headingonce'!r})
    quote = page.locator('h1').inner_text()
    record_evidence(page, 'price', quote)
    return record_evidence(page, 'price', quote)
    """, "count the heading price twice")
    assert "EVIDENCE_OCCURRENCE_EXHAUSTED" in heading_double["error"]

    twice, site = run_body(computed_server, f"""
    goto(page, {computed_server.url + '/twice'!r})
    rows = page.locator('.price')
    indices = []
    for i in range(rows.count()):
        indices.append(record_evidence(page, 'price row', rows.nth(i).inner_text()))
    return computed_answer('sum', indices, unit='£')
    """, "sum two identical real prices")
    assert twice["error"] is None
    assert twice["answer"] == "£20.00"
    assert len(twice["evidence"]) == 2
    assert sg.grounding(twice, site) is None

    revisited, _ = run_body(computed_server, f"""
    goto(page, {computed_server.url + '/once'!r})
    quote = page.locator('.price').inner_text()
    a = record_evidence(page, 'first visit price', quote)
    goto(page, {computed_server.url + '/once'!r})
    b = record_evidence(page, 'second visit price', quote)
    return computed_answer('sum', [a, b], unit='£')
    """, "record the same quote on two page visits")
    assert revisited["error"] is None
    assert revisited["answer"] == "£20.00"


def test_overlapping_spans_cannot_fund_two_operands_but_distinct_rows_can(computed_server):
    overlap, _ = run_body(computed_server, f"""
    goto(page, {computed_server.url + '/overlap'!r})
    row = page.locator('.total').inner_text()
    a = record_evidence(page, 'total row', row)
    b = record_evidence(page, 'price inside the same row', '$10.00')
    return computed_answer('sum', [a, b], unit='$')
    """, "use one total row as two operands")
    assert overlap["answer"] is None
    assert "EVIDENCE_ALREADY_CONSUMED" in overlap["error"]

    twice, site = run_body(computed_server, f"""
    goto(page, {computed_server.url + '/dollartwice'!r})
    rows = page.locator('.price')
    indices = []
    for i in range(rows.count()):
        indices.append(record_evidence(page, 'price row', rows.nth(i).inner_text()))
    return computed_answer('sum', indices, unit='$')
    """, "sum two identical dollar rows")
    assert twice["error"] is None
    assert twice["answer"] == "$20.00"
    assert len(twice["evidence"]) == 2
    assert sg.grounding(twice, site) is None


@pytest.mark.parametrize("second_quote", ("row", "'$10.00'"))
def test_mid_visit_dom_mutation_cannot_reuse_shifted_span(computed_server, second_quote):
    result, _ = run_body(computed_server, f"""
    goto(page, {computed_server.url + '/mutabletotal'!r})
    row = page.locator('.total').inner_text()
    a = record_evidence(page, 'total row', row)
    page.evaluate("() => document.querySelector('main').insertAdjacentHTML('afterbegin', '<div>Banner</div>')")
    b = record_evidence(page, 'shifted row', {second_quote})
    return computed_answer('sum', [a, b], unit='$')
    """, "reuse evidence after a mid-visit mutation")
    assert result["answer"] is None
    assert "EVIDENCE_PAGE_CHANGED" in result["error"]
    assert "computation" not in result


def test_mid_visit_append_of_a_real_second_row_can_repack(computed_server):
    result, site = run_body(computed_server, f"""
    goto(page, {computed_server.url + '/mutableappend'!r})
    rows = page.locator('.price')
    a = record_evidence(page, 'first price row', rows.nth(0).inner_text())
    page.evaluate("() => document.querySelector('main').insertAdjacentHTML('beforeend', '<div class=price>$10.00</div>')")
    b = record_evidence(page, 'appended price row', rows.nth(1).inner_text())
    return computed_answer('sum', [a, b], unit='$')
    """, "record a genuinely appended second row")
    assert result["error"] is None
    assert result["answer"] == "$20.00"
    assert len(result["evidence"]) == 2
    assert sg.grounding(result, site) is None


def _reuse_result(op="count"):
    url = "https://example.test/items"
    evidence = [{"label": "row", "quote": "1", "value": None, "url": url, "label_verified": False}]
    if op == "count":
        computation = {"op": "count", "evidence_indices": [0], "computed_value": 1,
                       "formatted": "1", "unit": "", "precision": 2}
        answer = "1"
    else:
        computation = {"op": op, "evidence_indices": [0], "computed_value": "1",
                       "formatted": "1.00", "unit": "", "precision": 2}
        answer = "1.00"
    return {"answer": answer, "error": None, "final_url": url, "final_text": "items",
            "evidence": evidence, "computation": computation}


def test_reuse_check_enforces_computation_and_evidence_contract():
    entry = {"answer_sig": {"requires_evidence": True, "computation_op": "count"}}
    missing_comp = _reuse_result()
    missing_comp.pop("computation")
    assert "required deterministic computation" in sg.reuse_check(missing_comp, "example.test", None, entry, exact=True)

    missing_evidence = _reuse_result()
    missing_evidence.pop("evidence")
    assert "required runtime evidence" in sg.reuse_check(missing_evidence, "example.test", None, entry, exact=True)

    changed_op = _reuse_result("sum")
    assert "computation op changed" in sg.reuse_check(changed_op, "example.test", None, entry, exact=True)


def test_computed_binding_skips_and_invalidates_compiled_http(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
    monkeypatch.setattr(store, "DB_URL", None)
    site, task_text = "example.test", "sum the item prices"
    c = store.conn()
    c.execute("INSERT INTO active VALUES (?, 1, 'now', 'test')", (site,))
    c.commit()
    script = tmp_path / "computed_script.py"
    script.write_text("def run(page, params):\n    return '1'\n", encoding="utf-8")
    base_key = store.save_shape(site, "sum item prices", None, {}, str(script), {}, task_text)
    store.index_task(site, task_text, base_key, {}, {})
    assert store.save_compiled(site, task_text, {"url": "https://example.test/items", "answer": "1"}) is True
    assert store.compiled_for(site, task_text)

    sig = {"requires_evidence": True, "computation_op": "sum"}
    store.index_task(site, task_text, base_key, {}, sig)
    assert store.compiled_for(site, task_text) is None

    shape_task = "sum prices for a shape save"
    store.index_task(site, shape_task, base_key, {}, {})
    assert store.save_compiled(site, shape_task, {"url": "https://example.test/items", "answer": "1"}) is True
    assert store.compiled_for(site, shape_task)
    store.save_shape(site, "sum item prices", None, {}, str(script), sig, shape_task)
    assert store.compiled_for(site, shape_task) is None

    def forbidden_compiled_lookup(*args):
        raise AssertionError("compiled HTTP lookup reached for a computed binding")

    monkeypatch.setattr(store, "compiled_for", forbidden_compiled_lookup)
    assert sg._http_replay({"task": task_text}, site, None, {"answer_sig": sig}, {"errors": []}, lambda *a: None) is None


def test_shape_reuse_persists_accepted_computation_contract(tmp_path, monkeypatch, computed_server):
    site = activate_store(tmp_path, monkeypatch, computed_server)
    script = tmp_path / "shape_script.py"
    script.write_text("def run(page, params):\n    return '1'\n", encoding="utf-8")
    shape_task = "How many books are listed in Mystery?"
    task_text = "How many books are listed in Fantasy?"
    shape_sig = sg.answer_sig("1")  # a pre-computed-answers shape signature: no evidence contract yet
    key = store.save_shape(site, "count cheap mystery books in {section}", None, {"section": "Mystery"},
                           str(script), shape_sig, shape_task)
    c = store.conn()
    store.upsert(c, "compiled", {"site": site, "task_key": store._task_key(task_text),
                                 "entry_json": '{"url": "' + computed_server.url + '/inventory", "answer": "1"}',
                                 "map_version": 1, "made_at": "now", "disabled": 0})
    c.commit()
    c.close()

    url = computed_server.url + "/inventory"

    def fake_execute(path, key=None, params=None, timeout=90):
        # Shape replay now requires target-identity evidence: this fixture page is for Fantasy, not the donor section.
        return {"answer": "1", "error": None, "final_url": url, "final_title": "Fantasy inventory",
                "final_text": "Fantasy inventory\ninventory", "run_s": 0.1, "requests": [],
                "evidence": [{"label": "cheap book", "quote": "Fantasy of the Vale £10.00", "value": None,
                              "url": url, "label_verified": True}],
                "computation": {"op": "count", "evidence_indices": [0], "computed_value": 1,
                                "formatted": "1", "unit": "", "precision": 2}}

    def fake_verify(model, system, user, **kw):
        assert system is sg.VERIFIER
        return {"json": {"verdict": "pass", "answer_span": ""}, "text": "", "usd": 0.0, "latency_s": 0.01}

    monkeypatch.setattr(sg, "execute", fake_execute)
    monkeypatch.setattr(sg.llm, "call", fake_verify)
    task = {"id": "shape-count", "site": site, "start_url": url, "task": task_text}
    got = sg.solve_script(task, "fake", reuse=True)
    assert got["reuse"] == "shape" and got["verified"] and got["shape_key"] == key

    indexed = store.indexed_task(site, task_text, start_url=url)
    assert indexed["answer_sig"]["requires_evidence"] is True
    assert indexed["answer_sig"]["computation_op"] == "count"
    assert store.compiled_for(site, task_text) is None


def test_exact_host_provenance_rejects_sibling_subdomains(monkeypatch):
    monkeypatch.setenv("ATLAS_ALLOWED_HOST", "a.github.io")
    assert rt_impl._url_on_allowed_host("https://a.github.io/page")
    assert rt_impl._url_on_allowed_host("https://www.a.github.io/page")
    assert not rt_impl._url_on_allowed_host("https://b.github.io/page")

    res = {"answer": "x", "error": None, "final_url": "https://b.github.io/page", "final_text": "x"}
    assert "off-site" in sg.grounding(res, "a.github.io")
    res["final_url"] = "https://www.a.github.io/page"
    assert sg.grounding(res, "a.github.io") is None

    evidence = {"answer": "x", "error": None, "final_url": "https://a.github.io/page", "final_text": "",
                "evidence": [{"label": "x", "quote": "x", "value": None, "url": "https://b.github.io/page"}]}
    assert "not on an allowed host" in sg.grounding(evidence, "a.github.io")


def test_session_new_capture_and_login_final_url_are_rejected(computed_server):
    captured, _ = run_body(computed_server, f"""
    goto(page, {computed_server.url + '/session/new'!r})
    record_evidence(page, 'session text', 'Session sign-in')
    """, "record evidence on a session sign-in page")
    assert captured["answer"] is None
    assert "EVIDENCE_LOGIN_PAGE" in captured["error"]

    fragmented, _ = run_body(computed_server, f"""
    goto(page, {computed_server.url + '/session/new#email'!r})
    record_evidence(page, 'session text', 'Session sign-in')
    """, "record evidence on a session sign-in fragment")
    assert fragmented["answer"] is None
    assert "EVIDENCE_LOGIN_PAGE" in fragmented["error"]

    site = urlsplit(computed_server.url).netloc
    final_login = {"answer": "x", "error": None, "final_url": computed_server.url + "/session/new",
                   "final_text": "x"}
    assert "sign-in page" in sg.grounding(final_login, site)


def test_login_query_parameter_does_not_make_results_page_a_login_page(computed_server):
    result, site = run_body(computed_server, f"""
    goto(page, {computed_server.url + '/results?next=/login'!r})
    i = record_evidence(page, 'results heading', 'Results ready')
    return computed_answer('count', [i])
    """, "record evidence on a results page with a login handoff")
    assert result["error"] is None
    assert result["answer"] == "1"
    assert sg.grounding(result, site) is None


def test_signed_currency_ambiguous_quotes_and_exact_fraction_arithmetic():
    for quote, expected in (("-$1,234.50", "-1234.50"), ("-£34.50", "-34.50"), ("-€10.00", "-10.00")):
        assert rt_impl._compute_operation("sum", [{"label": "x", "quote": quote}], precision=2)[0] == expected

    entries = [{"label": "negative", "quote": "-$1,234.50"}, {"label": "positive", "quote": "$34.50"}]
    formatted, raw = rt_impl._compute_operation("sum", entries, precision=2)
    assert (formatted, raw) == ("-1200.00", "-1200")
    assert rt_impl._compute_operation("sum", entries, unit="$", precision=2)[0] == "-$1200.00"

    with pytest.raises(ValueError, match="AMBIGUOUS_NUMERIC_QUOTE"):
        rt_impl._compute_operation("sum", [{"label": "sku", "quote": "SKU 42: $12.50"}])
    with pytest.raises(ValueError, match="COMPUTATION_BAD_NUMBER"):
        rt_impl._compute_operation("sum", [{"label": "bad grouping", "quote": "1,2"}])

    huge_text = "12345678901234567890123456789"
    formatted, raw = rt_impl._compute_operation("sum", [{"label": "huge", "quote": huge_text}], precision=2)
    assert (formatted, raw) == (huge_text + ".00", huge_text)

    huge = 10 ** 28
    exact_entries = [{"label": "huge", "quote": str(huge)}, {"label": "one", "quote": "1"},
                     {"label": "negative huge", "quote": f"-{huge}"}]
    formatted, raw = rt_impl._compute_operation("sum", exact_entries, precision=2)
    assert (formatted, raw) == ("1.00", "1")


def test_verifier_sees_all_computation_operands_in_full_or_grounding_fails():
    site, url = "example.test", "https://example.test/items"

    def entry(i, quote="1"):
        return {"label": f"row {i}", "quote": quote, "value": None, "url": url, "label_verified": False}

    evidence = [entry(i) for i in range(90)]
    long_quote = "x" * 700
    evidence[89]["quote"] = long_quote
    res = {"answer": "1", "error": None, "final_url": url, "final_text": "items", "evidence": evidence,
           "computation": {"op": "count", "evidence_indices": [89], "computed_value": 1,
                           "formatted": "1", "unit": "", "precision": 2}}
    shown = sg.observe_text(res)
    assert "[89]" in shown
    assert long_quote in shown
    assert sg.grounding(res, site) is None

    big_evidence = [entry(i, "x" * 1800) for i in range(4)]
    over_budget = {"answer": "4", "error": None, "final_url": url, "final_text": "items", "evidence": big_evidence,
                   "computation": {"op": "count", "evidence_indices": [0, 1, 2, 3], "computed_value": 4,
                                   "formatted": "4", "unit": "", "precision": 2}}
    assert "exceeds the verifier observation budget" in sg.grounding(over_budget, site)


def test_gate_audit_passes_with_computed_helpers(tmp_path, monkeypatch):
    assert "record_evidence" in sg.RT and "computed_answer" in sg.RT
    assert "record_evidence" in sg.WRITER and "computed_answer" in sg.WRITER
    db = tmp_path / "audit.db"
    monkeypatch.setattr(store, "DB", db)
    monkeypatch.setattr(store, "DB_URL", None)
    site = "docs.example"
    task = "Count the documented releases."
    code = """def run(page, params):
    goto(page, 'https://docs.example/releases')
    rows = page.locator('.release')
    indices = []
    for i in range(rows.count()):
        indices.append(record_evidence(page, 'release', rows.nth(i).inner_text()))
    return computed_answer('count', indices)
"""
    path = sg.write_file(site, task, code, 1)
    store.save_shape(site, "count documented releases", "docs", {}, str(path), {}, task)

    proc = subprocess.run(
        [sys.executable, "-m", "eval.gate_audit", "--json"], cwd=ATLAS,
        env={**os.environ, "ATLAS_DB": str(db), "ATLAS_DB_URL": ""},
        text=True, capture_output=True, timeout=20,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    report = json.loads(proc.stdout)
    assert report["ok"] is True
    assert report["stored"]["scripts_checked"] == 1
    assert report["stored"]["violations"] == []
