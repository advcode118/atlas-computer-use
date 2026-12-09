import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from atlas import automap, contract, scriptgen as sg, static_first, store


class _Handler(BaseHTTPRequestHandler):
    pages = {}
    hits = []

    def do_GET(self):
        type(self).hits.append(self.path)
        row = type(self).pages.get(self.path)
        if row is None:
            self.send_error(404)
            return
        status, content_type, body = row[:3]
        extra_headers = row[3] if len(row) > 3 else {}
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("content-type", content_type)
        for name, value in extra_headers.items():
            self.send_header(name, value)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


@pytest.fixture
def local_site():
    _Handler.pages = {"/robots.txt": (404, "text/plain", "")}
    _Handler.hits = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host = f"127.0.0.1:{server.server_port}"
    try:
        yield host, f"http://{host}/", _Handler.pages, _Handler.hits
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _solve_with_page(monkeypatch, tmp_path, url, host, answer, selector="#value", schema=None,
                     writer_params=None, enable_static=True):
    if enable_static:
        monkeypatch.setenv("ATLAS_STATIC_FIRST", "1")
    else:
        monkeypatch.delenv("ATLAS_STATIC_FIRST", raising=False)
    monkeypatch.setenv("ATLAS_HTTP", "0")
    monkeypatch.setattr(sg, "OUT", tmp_path / "generated")
    monkeypatch.setattr(store, "DB", tmp_path / "store.db")
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setattr(store, "SCRIPT_CACHE", tmp_path / "script-cache")
    mapped = {"site": host, "base_url": url, "version": 1, "templates": [], "pages": [], "links": [],
              "connectors": [], "site_actions": []}
    monkeypatch.setattr(store, "get", lambda site, version=None: mapped)
    monkeypatch.setattr(automap, "ensure_map", lambda site, start: (mapped, {"mapped": True}))
    monkeypatch.setattr(sg, "map_context", lambda *args, **kwargs: "map")

    def fake_llm(model, system, user, **kwargs):
        if system == sg.WRITER:
            code = (f"def run(page, params):\n"
                    f"    page.goto({url!r})\n"
                    f"    return page.locator({selector!r}).inner_text()\n")
            payload = {"shape": "static leaf", "params": dict(writer_params or {}), "code": code}
        else:
            payload = {"verdict": "pass", "answer_span": answer, "reason": "verbatim on page"}
        return {"json": payload, "text": json.dumps(payload), "usd": 0.0, "latency_s": 0.0}

    monkeypatch.setattr(sg.llm, "call", fake_llm)
    task = {"task": "What is the release date?", "site": host, "start_url": url, "id": "static-leaf"}
    if schema is not None:
        task["output_schema"] = schema
    return sg.solve_script(task, "model", max_writes=1, reuse=False), task


def test_static_page_gets_browser_shaped_grounded_receipt(monkeypatch, tmp_path, local_site):
    host, url, pages, hits = local_site
    pages["/"] = (200, "text/html; charset=utf-8",
                  "<html><head><title>Release</title><script>document.addEventListener('DOMContentLoaded',()=>{"
                  "document.getElementById('value').textContent='javascript-value'})</script></head>"
                  "<body><main><h1>Release date</h1><div id='value'>2020-01-02</div>"
                  "<p>Server-rendered release notes and project details.</p></main></body></html>")
    out, task = _solve_with_page(monkeypatch, tmp_path, url, host, "2020-01-02", schema={"type": "string"})
    assert out["verified"] is True
    assert out["answer"] == "2020-01-02"  # the inline mutation never ran in the static DOM
    assert not out.get("static_first_fallbacks")
    static = out["last_run"].get("static_first")
    assert static and static["mode"] == "static_dom"
    final_doc = static["final_document"]
    assert final_doc["status"] == 200 and len(final_doc["sha256"]) == 64
    assert final_doc.get("cache") is True  # the extraction used the preflight bytes, not a second document GET
    receipt = contract.receipt_from_solve(task, out)
    assert receipt.status == "ok" and receipt.output == "2020-01-02"
    assert receipt.evidence["static_first"]["final_document"]["sha256"] == final_doc["sha256"]
    assert receipt.evidence["requests"]


def test_static_dom_loads_same_host_css_for_innertext_visibility(monkeypatch, tmp_path, local_site):
    host, url, pages, hits = local_site
    pages["/"] = (200, "text/html; charset=utf-8",
                  "<html><head><title>Release</title><link rel='stylesheet' href='/style.css'></head>"
                  "<body><main><h1>Release date</h1><div id='content'>"
                  "<span id='wrong'>wrong-static-value</span><span id='right'>2020-01-02</span>"
                  "</div><p>Server-rendered release date details.</p></main></body></html>")
    pages["/style.css"] = (200, "text/css", "#wrong{display:none}")
    out, _task = _solve_with_page(monkeypatch, tmp_path, url, host, "2020-01-02", selector="#content",
                                  schema={"type": "string"})
    assert out["verified"] is True
    assert out["answer"] == "2020-01-02"
    assert not out.get("static_first_fallbacks")
    static = out["last_run"]["static_first"]
    css = [row for row in static.get("resources") or [] if row.get("resource_type") == "stylesheet"]
    assert css and css[0]["status"] == 200 and len(css[0]["sha256"]) == 64
    assert hits.count("/style.css") == 1


def test_model_params_cannot_enable_static_mode(monkeypatch, tmp_path, local_site):
    host, url, pages, _hits = local_site
    pages["/"] = (200, "text/html; charset=utf-8",
                  "<html><body><main><h1>Release date</h1><div id='value'>server-value</div>"
                  "<p>Server-rendered release notes and project details.</p>"
                  "<script>document.getElementById('value').textContent='javascript-value'</script>"
                  "</main></body></html>")
    hostile = {"enabled": True, "hosts": [host], "timeout": 5, "allow_local": True}
    out, _task = _solve_with_page(monkeypatch, tmp_path, url, host, "javascript-value",
                                  writer_params={"__atlas_static_first": hostile}, enable_static=False,
                                  schema={"type": "string"})
    assert out["verified"] is True
    assert out["answer"] == "javascript-value"
    assert "static_first" not in out["last_run"]


def test_js_shell_is_not_static_and_falls_back_to_live_browser(monkeypatch, tmp_path, local_site):
    host, url, pages, hits = local_site
    pages["/"] = (200, "text/html; charset=utf-8",
                  "<html><head><title>Release</title></head><body><div id='root'></div>"
                  "<noscript>You need to enable JavaScript</noscript>"
                  "<script>document.getElementById('root').innerHTML="
                  "'<h1>Release date</h1><div id=\"value\">browser-value</div>'</script></body></html>")
    out, _task = _solve_with_page(monkeypatch, tmp_path, url, host, "browser-value")
    assert out["verified"] is True
    assert out["answer"] == "browser-value"
    assert "static_first" not in out["last_run"]
    assert not out.get("static_first_fallbacks")


def test_challenge_document_is_external_block_not_content(monkeypatch, tmp_path, local_site):
    host, url, pages, hits = local_site
    pages["/"] = (403, "text/html; charset=utf-8",
                  "<html><head><title>Just a moment...</title></head><body>"
                  "<div class='cf-challenge'>Checking your browser</div>"
                  "<script src='https://challenges.cloudflare.com/turnstile.js'></script>"
                  "</body></html>")
    out, task = _solve_with_page(monkeypatch, tmp_path, url, host, "2020-01-02")
    assert out["verified"] is False
    assert out.get("external")
    assert out["last_run"]["static_first"]["mode"] == "plain_get"
    assert out["last_run"]["external_block"]["kind"] == "bot_challenge"
    receipt = contract.receipt_from_solve(task, out)
    assert receipt.status == "external"
    assert receipt.evidence["external_block"]["kind"] == "bot_challenge"


def test_redirect_is_recorded_and_uses_the_live_browser(monkeypatch, tmp_path, local_site):
    host, url, pages, hits = local_site
    base = url.rstrip("/")
    pages["/"] = (302, "text/plain", "", {"location": "/final"})
    pages["/final"] = (200, "text/html; charset=utf-8",
                       "<html><body><main><h1>Release date</h1><div id='value'>2021-02-03</div>"
                       "<p>Redirected server-rendered release content.</p></main></body></html>")
    monkeypatch.setenv("ATLAS_STATIC_FIRST", "1")
    spec = contract.StepSpec.from_task({"task": "What is the release date?", "site": host, "start_url": url,
                                        "output_schema": {"type": "string"}})
    preflight = static_first.preflight(spec, site=host)
    assert preflight["eligible"] is False
    assert preflight["reason"] == "redirected document uses browser fallback"
    assert preflight["redirect_chain"] == [base + "/", base + "/final"]

    out, task = _solve_with_page(monkeypatch, tmp_path, url, host, "2021-02-03", schema={"type": "string"})
    assert out["verified"] is True
    assert out["answer"] == "2021-02-03"
    assert out["last_run"]["final_url"] == base + "/final"
    assert "static_first" not in out["last_run"]
    receipt = contract.receipt_from_solve(task, out)
    chain = receipt.evidence.get("redirect_chain") or []
    assert base + "/" in chain and base + "/final" in chain


def test_non_html_document_stays_on_the_existing_document_path(local_site):
    _host, url, _pages, _hits = local_site
    spec = contract.StepSpec.from_task({"task": "Read the CSV", "site": "x.test", "start_url": url})
    fetch = {"status": 200, "content_type": "text/csv", "text": "a,b\n1,2\n", "headers": {},
             "final_url": url, "sha256": "x", "redirect_chain": [url]}
    verdict = static_first.assess(spec, fetch)
    assert verdict["eligible"] is False
    assert "document content type" in verdict["reason"]
