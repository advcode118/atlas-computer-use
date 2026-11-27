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
    return computed_answer('compare', [a, b], unit='£',
        format_str='{{lower_label}} is cheaper than {{higher_label}} by {{difference_text}}')
    """
    result, site = run_body(computed_server, body, "compare item prices")
    assert result["error"] is None
    assert result["answer"] == "Item B is cheaper than Item A by £12.50"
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
