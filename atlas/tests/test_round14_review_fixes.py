import json
import subprocess
import threading
import time

import pytest

from atlas import contract, llm, rt, runtime, scriptgen


class Req:
    def __init__(self, url, resource_type="xhr", body="{}", navigation=True, main_frame=True):
        self.method = "POST"
        self.url = url
        self.resource_type = resource_type
        self.post_data = body
        self.headers = {"content-type": "application/json"}
        self.navigation = navigation
        self.main_frame = main_frame

    def is_navigation_request(self):
        return self.navigation


def form_event(url, label="Find Flights", **flags):
    return {"action": url, "method": "POST", "submit_label": label, "_received_at": time.monotonic(),
            "password": False, "payment": False, "credential": False, "file_upload": False, **flags}


def test_round14_form_navigation_classification_precision_and_recall():
    env = {"ATLAS_EFFECT_CLASS": "read_only", "ATLAS_PARAMS": json.dumps({"query": "tea"})}
    url = "https://shop.test/search"
    events = [form_event(url)]
    req = Req(url, resource_type="document", body="q=tea")
    assert rt._write_request_class(req, env, form_events=events) == "form_navigation"
    # Recall for the live regression depends on the positive form event and main-frame document navigation.
    assert contract.request_is_form_navigation({"kind": "form_navigation", "sends_slot": True})
    assert contract.observed_side_effects({"requests": [{"kind": "form_navigation", "sends_slot": True}],
                                           "final_url": url}) == []
    # Precision: commit labels, sensitive fields, files, missing provenance and XHR all stay fail-closed.
    assert rt._write_request_class(req, env, form_events=[form_event(url, "Purchase")]) == "external_write"
    assert rt._write_request_class(req, env, form_events=[form_event(url, payment=True)]) == "external_write"
    assert rt._write_request_class(req, env, form_events=[form_event(url, password=True)]) == "external_write"
    assert rt._write_request_class(req, env, form_events=[form_event(url, file_upload=True)]) == "external_write"
    assert rt._write_request_class(req, env, form_events=[]) == "external_write"
    xhr = Req(url, resource_type="xhr", navigation=False)
    assert rt._write_request_class(xhr, env, form_events=events) == "external_write"


def test_round14_telemetry_positive_identification_and_session_slots():
    env = {"ATLAS_EFFECT_CLASS": "session_write", "ATLAS_PARAMS": json.dumps({"sku": "SKU-1"})}
    app_log = Req("https://shop.test/log", body=json.dumps({"sku": "SKU-1", "quantity": 1}))
    assert rt._write_request_class(app_log, env) == "external_write"
    app_log = Req("https://shop.test/log", body=json.dumps({"event": "add_to_cart", "sku": "SKU-9", "quantity": 1}))
    assert rt._write_request_class(app_log, env) == "external_write"
    analytics = Req("https://shop.test/analytics/collect", body=json.dumps({"event": "page_view", "url": "/"}))
    assert rt._write_request_class(analytics, env) == "telemetry"
    beacon = Req("https://shop.test/beacon", resource_type="beacon", body="opaque")
    assert rt._write_request_class(beacon, env) == "telemetry"
    cart = Req("https://shop.test/cart/add", body=json.dumps({"sku": "SKU-1", "quantity": 1}))
    assert rt._write_request_class(cart, env) == "session_operation"
    env["ATLAS_EFFECT_CLASS"] = "read_only"
    assert rt._write_request_class(cart, env) == "external_write"


def test_round14_post_search_form_passes_read_only_guard(tmp_path, monkeypatch):
    http = pytest.importorskip("http.server")
    pw = pytest.importorskip("playwright.sync_api")
    counts = {"post": 0}

    class H(http.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            body = b'''<html><body><main><form method="post" action="/search">
<select name="from"><option>LHR</option></select><select name="to"><option>JFK</option></select>
<input type="hidden" name="q" value="tea"><button type="submit">Find Flights</button></form></main></body></html>'''
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            counts["post"] += 1
            body = b"<html><body><main><h1>Flights</h1><p>tea results</p></main></body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        monkeypatch.setenv("ATLAS_EFFECT_CLASS", "read_only")
        monkeypatch.setenv("ATLAS_PARAMS", json.dumps({"query": "tea", "__atlas_allowed_host": base.split("//", 1)[1],
                                                        "__max_external_operations": 0}))

        def run(page):
            page.goto(base + "/", wait_until="domcontentloaded")
            page.click("button[type=submit]")
            page.wait_for_url(base + "/search", timeout=5000)
            return "done"

        with pw.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                out = rt.run_in_browser(browser, run)
            finally:
                browser.close()
        assert out["error"] is None
        assert counts["post"] == 1
        assert any(isinstance(r, dict) and r.get("kind") == "form_navigation" for r in out["requests"])
    finally:
        server.shutdown()
        server.server_close()


def test_round14_zero_results_is_region_bound():
    page = "Search results: 1 product\nTea $8\nRelated items\nNo results found"
    assert not contract.zero_results_evidence(page, "Related items\nNo results found")
    spec = contract.StepSpec("Collect matching results", task_kind="extract_records", output_schema={"type": "array"})
    negative = {"answer": [], "final_url": "https://shop.test/s", "final_text": page,
                "final_results_text": "Related items\nNo results found", "final_links": [], "requests": []}
    positive = dict(negative, final_results_text="Search results\nNo results found")
    assert scriptgen.grounding(negative, "shop.test", spec) is not None
    assert scriptgen.grounding(positive, "shop.test", spec) is None
    assert positive["verified_empty_results"] is True


def test_round14_url_binding_requires_consuming_component():
    code = ('def run(page, params):\n'
            '    branch, page_size = params["branch"], 20\n'
            '    url = f"https://shop.test/list?page_size={page_size}&branch={branch}"\n'
            '    goto(page, url)\n')
    assert scriptgen.infer_url_slot_map(code, {"branch": "20"}, "https://shop.test/list?page_size=20") == {}
    assert scriptgen.infer_url_slot_map(code, {"branch": "20"},
                                        "https://shop.test/list?page_size=20&branch=20") == {
        "branch": {"query": ["branch"], "path": [], "fragment": []}}
    path_code = ('def run(page, params):\n'
                 '    goto(page, f"https://shop.test/{params[\'category\']}?size=20")\n')
    assert scriptgen.infer_url_slot_map(path_code, {"category": "20"}, "https://shop.test/x?size=20") == {}


def test_round14_exact_json_required_in_browser_reuse(monkeypatch):
    monkeypatch.setattr(scriptgen, "grounding", lambda *a, **k: None)
    entry = {"answer_sig": {"exact_json_required": True}, "template": None}
    res = {"answer": "Exact Title  ", "final_url": "https://shop.test/i", "final_text": "Exact Title",
           "final_links": [], "requests": [], "evidence": [{"kind": "network_json", "value": "Exact Title  "}],
           "network_json": [{"data": {"title": "Exact Title  "}}], "json_exact_matches": []}
    why = scriptgen.reuse_check(dict(res), "shop.test", None, entry, exact=True)
    assert why == "replayed observation lacks the verified exact JSON scalar evidence"
    res["json_exact_matches"] = [{"context": "answer", "value": "Exact Title  "}]
    assert scriptgen.reuse_check(dict(res), "shop.test", None, entry, exact=True) is None


def test_round14_dom_capture_requires_repeated_record_elements():
    pw = pytest.importorskip("playwright.sync_api")
    html = '''<main><div class="search-results"><div class="row">Alice: 1972</div>
    <div class="row">Brian: 1980</div></div><div class="result-summary">Summary panel</div></main>'''
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.set_content(html)
            data = page.evaluate(rt.PAGE_TEXT_JS)
        finally:
            browser.close()
    assert "Alice: 1972" in data["row_texts"] and "Brian: 1980" in data["row_texts"]
    assert "Alice: 1972 Brian: 1980" not in data["row_texts"]
    assert not any(row.startswith("Summary panel") for row in data["row_texts"])


def test_round14_claude_postlaunch_io_failure_keeps_reservation(monkeypatch, tmp_path):
    monkeypatch.setattr(llm, "CLAUDE_LEDGER", tmp_path / "led.json")
    monkeypatch.setattr(llm, "LEDGER", tmp_path / "openai-led.json")
    monkeypatch.setattr(llm, "_auth_ok", [{"authMethod": "oauth_token", "_checked_epoch": llm.time.time()}])
    import shutil
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/claude")

    class BrokenPipePopen:
        def __init__(self, cmd, **kw):
            self.returncode = None

        def communicate(self, input=None, timeout=None):
            raise BrokenPipeError("pipe closed after launch")

        def kill(self):
            pass

    monkeypatch.setattr(subprocess, "Popen", BrokenPipePopen)
    monkeypatch.setattr(llm.time, "sleep", lambda _s: None)
    with pytest.raises(llm.ProviderUnavailable) as exc:
        llm.claude_call("claude-sonnet", "sys", "hi", timeout=10)
    assert not getattr(exc.value, "_atlas_pre_send", False)
    assert "after launch" in str(exc.value)
    led = json.loads((tmp_path / "led.json").read_text())
    assert all(row.get("status") == "unreconciled" for row in led.get("reservations", {}).values())


def test_round14_deadline_covers_worker_acquisition_and_reaches_executor(monkeypatch):
    monkeypatch.setenv("ATLAS_WORKERS", "1")
    pool = runtime._Pool()
    worker = object()
    pool.workers = [worker]
    pool.busy = {worker}
    with pytest.raises(runtime._WorkerWaitTimedOut):
        pool.take(deadline=time.monotonic() + 0.01)
    seen = {}

    def fake_run_script(path, **kw):
        seen.update(kw)
        return {"answer": "x"}

    monkeypatch.setattr(scriptgen, "run_script", fake_run_script)
    deadline = time.monotonic() + 5
    token = scriptgen._LEAF_DEADLINE.set(deadline)
    try:
        scriptgen.execute("def run(page, params): return 'x'", timeout=30, key="shop.test")
    finally:
        scriptgen._LEAF_DEADLINE.reset(token)
    assert seen["deadline"] == deadline and seen["timeout"] <= 30


def test_round14_evidence_dedupe_uses_exported_excerpt():
    hidden = "Z" * contract.FINAL_TEXT_EXPORT_CHARS + " Unique Exported Title"
    run = {"final_url": "https://shop.test/item/1", "final_text": hidden,
           "final_attributes": ["Unique Exported Title"],
           "final_attribute_details": [["a", "title", "Unique Exported Title"]]}
    rows = contract.answer_page_evidence_excerpts({"title": "Unique Exported Title"}, run)
    assert rows == [{"url": run["final_url"], "excerpt": "Unique Exported Title", "source": "attribute"}]
    visible = dict(run, final_text="Unique Exported Title" + "Z" * contract.FINAL_TEXT_EXPORT_CHARS)
    assert contract.answer_page_evidence_excerpts({"title": "Unique Exported Title"}, visible) == []


def test_round14_malformed_worker_reply_is_post_dispatch_audit_loss():
    worker = runtime._Worker()
    worker.p = type("P", (), {"poll": lambda self: None,
                              "stdin": type("S", (), {"write": lambda self, s: None,
                                                       "flush": lambda self: None})()})()
    import queue
    worker.q = queue.Queue()
    worker.q.put("this is not json")
    worker.kill = lambda: None
    out = worker.run("x.py", {}, 1)
    assert out["infra_kind"] == "worker_protocol_error"
    assert out["requests_lost"] is True and not out.get("not_dispatched")
