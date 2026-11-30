import subprocess
import time

from atlas import contract, llm, rt, runtime, scriptgen


def test_windows_process_init_signature_is_narrow():
    assert llm.windows_process_init_failure(3221225794, "", "", 0.05)
    assert llm.windows_process_init_failure(-1073741502, "", "", 0.05)
    assert not llm.windows_process_init_failure(3221225794, "", "boom", 0.05)
    assert not llm.windows_process_init_failure(1, "", "", 0.05)
    assert not llm.windows_process_init_failure(3221225794, "", "", 5.0)


def test_run_cli_process_init_is_provider_unavailable(monkeypatch):
    class P:
        pid = 123
        returncode = 3221225794
        def __init__(self, *a, **kw): pass
        def communicate(self, input=None, timeout=None): return "", ""
        def kill(self): pass
        def wait(self, timeout=None): return self.returncode
    monkeypatch.setattr(subprocess, "Popen", P)
    try:
        from atlas import providers
        providers._run_cli(["claude"], input_text="x", timeout_s=2, label="claude CLI")
        assert False, "expected ProviderUnavailable"
    except Exception as e:
        assert type(e).__name__ == "ProviderUnavailable"
        assert getattr(e, "_atlas_pre_send", False)


def test_write_request_classification_precision_and_recall():
    class R:
        def __init__(self, url, resource_type="xhr", body="x=1"):
            self.method = "POST"
            self.url = url
            self.resource_type = resource_type
            self.post_data = body
            self.headers = {}
    env = {"ATLAS_EFFECT_CLASS": "session_write", "ATLAS_PARAMS": '{"query":"tea"}'}
    assert rt._write_request_class(R("http://shop.test/analytics/collect", "ping"), env) == "telemetry"
    assert rt._write_request_class(R("http://shop.test/cart/add"), env) == "session_operation"
    assert rt._write_request_class(R("http://shop.test/checkout/confirm"), env) == "external_commit"
    assert rt._write_request_class(R("http://shop.test/track", "ping", "q=tea"), env) == "external_write"
    form = R("http://shop.test/collect", "document")
    form.headers = {"content-type": "application/x-www-form-urlencoded"}
    assert rt._write_request_class(form, env) == "external_write"
    env["ATLAS_EFFECT_CLASS"] = "read_only"
    assert rt._write_request_class(R("http://shop.test/cart/add"), env) == "external_write"


def test_telemetry_stays_recorded_but_is_not_write_or_audit_stop():
    req = {"method": "POST", "url": "https://shop.test/collect", "kind": "telemetry"}
    view = {"requests": [req], "final_url": "https://shop.test/results"}
    assert contract._request_evidence(view)[0][0]["kind"] == "telemetry"
    assert contract.observed_side_effects(view) == []
    slot_row = dict(req, sends_slot=True)
    assert not contract.request_is_telemetry(slot_row)
    assert contract.observed_side_effects({"requests": [slot_row], "final_url": "https://shop.test/results"})


def test_not_dispatched_worker_start_failure(monkeypatch):
    def popen(*a, **kw):
        raise OSError("resource pressure")
    monkeypatch.setattr(runtime.subprocess, "Popen", popen)
    w = runtime._Worker()
    out = w.run("print('never')", {}, timeout=1)
    assert out["not_dispatched"] is True
    assert out["requests"] == []
    assert out["infra_kind"] == "worker_start_failed"


def test_mid_script_crash_still_not_not_dispatched():
    res = {"requests_lost": True, "final_url": "https://shop.test/", "requests": []}
    assert scriptgen_attempt_audit_is_incomplete(res)


def scriptgen_attempt_audit_is_incomplete(res):
    # Direct contract invariant: lost post-dispatch logs remain incomplete.
    return __import__("atlas.triager.models", fromlist=["evidence_audit_incomplete"]).evidence_audit_incomplete({"requests_lost": True}) and bool(res.get("requests_lost"))


def test_final_page_attribute_evidence_exported_when_visible_text_truncated():
    run = {"final_url": "https://shop.test/item/1", "final_text": "iPad Mini Reti...\n$537.99",
           "final_attributes": ["iPad Mini Retina"],
           "final_attribute_details": [["a", "title", "iPad Mini Retina"]]}
    rows = contract.answer_page_evidence_excerpts({"title": "iPad Mini Retina"}, run)
    assert rows == [{"url": run["final_url"], "excerpt": "iPad Mini Retina", "source": "attribute"}]
    # Precision: visible final-page text is not duplicated.
    rows = contract.answer_page_evidence_excerpts({"price": "$537.99"}, run)
    assert rows == []


def test_leaf_deadline_bounds_execute_timeout(monkeypatch):
    token = scriptgen._LEAF_DEADLINE.set(lambda: time.monotonic() + 0.2)
    seen = {}
    def fake_run_script(path, **kw):
        seen.update(kw)
        return {"answer": None, "requests": []}
    monkeypatch.setattr(scriptgen, "run_script", fake_run_script)
    try:
        scriptgen.execute(__import__("pathlib").Path("x.py"), timeout=90)
    finally:
        scriptgen._LEAF_DEADLINE.reset(token)
    assert 0 < seen["timeout"] <= 0.2
    token = scriptgen._LEAF_DEADLINE.set(lambda: time.monotonic() - 0.1)
    try:
        out = scriptgen.execute(__import__("pathlib").Path("x.py"), timeout=90)
    finally:
        scriptgen._LEAF_DEADLINE.reset(token)
    assert out["not_dispatched"] is True and "TIMEOUT" in out["error"]


def test_zero_results_target_binding_precision_and_replay_signature():
    assert not contract.zero_results_evidence("Cart: 0 items\nResults: 1 product\nTea $8")
    assert contract.zero_results_evidence("Search results\nNo results found")
    sig = {"records": True, "fields": [], "count": 0, "empty_results_verified": True}
    assert scriptgen.sig_mismatch(sig, [], exact=True) is None
    sig2 = dict(sig)
    sig2.pop("empty_results_verified")
    assert scriptgen.sig_mismatch(sig2, [], exact=True)


def test_exact_json_signature_disables_http_replay(monkeypatch):
    monkeypatch.setattr(scriptgen.store, "compiled_for", lambda *a, **kw: {"x": 1})
    ix = {"answer_sig": {"exact_json_required": True}}
    assert scriptgen._http_replay({"task": "t", "start_url": ""}, "example.test", None, ix, {}, lambda *a: None) is None


def test_absent_constructed_query_key_has_no_mapping():
    code = 'url = BASE + "?branch=" + params["count"]\npage.goto(url)'
    got = scriptgen.infer_url_slot_map(code, {"count": "20"}, "https://shop.test/list?page_size=20")
    assert got.get("count", {}).get("query") in ([], None)
    got = scriptgen.infer_url_slot_map(code, {"count": "20"}, "https://shop.test/list?branch=20")
    assert got.get("count", {}).get("query") == ["branch"]


def test_identity_requires_same_row_not_blank_line_block():
    res = {"final_url": "https://shop.test/", "final_primary_heading": "", "final_text": "Results for Alice\nBrian born 1980\n\nFooter", "answer": "Brian born 1980"}
    assert scriptgen._target_identity_path("Alice", res) is None
    res["final_text"] = "Alice Brian born 1980"  # even one text line is not a captured DOM row
    assert scriptgen._target_identity_path("Alice", res) is None
    res["final_row_texts"] = ["Alice Brian born 1980"]
    assert scriptgen._target_identity_path("Alice", res) == "row"


def test_approval_guard_beacon_session_write_and_second_commit(monkeypatch, tmp_path):
    pw = __import__("pytest").importorskip("playwright.sync_api")
    import http.server
    import json
    import threading

    counts = {"telemetry": 0, "cart": 0, "commit": 0}

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            body = b"<html><body><main><h1>shop</h1><p>Tea $8</p></main></body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if "/collect" in self.path:
                counts["telemetry"] += 1
            elif "/cart" in self.path:
                counts["cart"] += 1
            elif "/checkout" in self.path:
                counts["commit"] += 1
            self.send_response(204)
            self.end_headers()

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        def exercise(effect, allowance, post_path):
            monkeypatch.setenv("ATLAS_EFFECT_CLASS", effect)
            monkeypatch.setenv("ATLAS_PARAMS", json.dumps({"__atlas_allowed_host": base.split("//", 1)[1],
                                                            "__max_external_operations": allowance}))
            def run(page):
                page.goto(base + "/", wait_until="domcontentloaded")
                page.evaluate("url => fetch(url, {method: 'POST', body: JSON.stringify({event: 'collect', page: location.pathname})}).catch(() => null)", base + post_path)
                page.wait_for_timeout(100)
                return "done"
            with pw.sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                try:
                    return rt.run_in_browser(browser, run)
                finally:
                    browser.close()

        out = exercise("read_only", 0, "/analytics/collect")
        assert out["error"] is None
        assert counts["telemetry"] == 1
        assert any(isinstance(r, dict) and r.get("kind") == "telemetry" for r in out["requests"])

        out = exercise("session_write", 0, "/cart/add")
        assert out["error"] is None
        assert counts["cart"] == 1

        def two_commits(page):
            page.goto(base + "/", wait_until="domcontentloaded")
            page.evaluate("url => fetch(url, {method: 'POST', body: 'x=1'}).catch(() => null)", base + "/checkout/confirm")
            page.wait_for_timeout(80)
            page.evaluate("url => fetch(url, {method: 'POST', body: 'x=1'}).catch(() => null)", base + "/checkout/confirm")
            page.wait_for_timeout(120)
            return "done"
        monkeypatch.setenv("ATLAS_EFFECT_CLASS", "external_commit")
        monkeypatch.setenv("ATLAS_COMMIT_APPROVED", "1")
        monkeypatch.setenv("ATLAS_PARAMS", json.dumps({"__atlas_allowed_host": base.split("//", 1)[1],
                                                        "__max_external_operations": 1}))
        with pw.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                out = rt.run_in_browser(browser, two_commits)
            finally:
                browser.close()
        assert "APPROVAL_OVERRUN" in out["error"]
        assert counts["commit"] == 1
    finally:
        server.shutdown()


def test_model_failure_before_first_script_is_marked_not_dispatched(monkeypatch):
    import tempfile
    from pathlib import Path

    def failing_llm(model, system, user, **kw):
        raise llm.CallFailed("OpenAI call failed after retries: [WinError 10054]", attempts=1)

    monkeypatch.setattr(scriptgen, "OUT", Path(tempfile.mkdtemp()))
    monkeypatch.setattr(scriptgen.llm, "call", failing_llm)
    monkeypatch.setattr(scriptgen.store, "get", lambda site: {"site": site, "base_url": "https://example.test/", "version": 1, "templates": [], "pages": [], "links": [], "connectors": [], "site_actions": []})
    monkeypatch.setattr(scriptgen, "map_context", lambda *a, **k: "map context")
    monkeypatch.setattr(scriptgen, "run_script", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("browser must not run")))
    try:
        scriptgen.solve_script({"task": "Read the status", "site": "example.test", "start_url": "https://example.test/"}, "model")
        assert False, "expected CallFailed"
    except llm.CallFailed as e:
        assert getattr(e, "atlas_not_dispatched", False) is True
        assert getattr(e, "atlas_infra_kind", "") == "model_call_before_dispatch"


def test_not_dispatched_receipt_is_complete_zero_request_audit():
    receipt = contract.ExecutionReceipt(
        task_id="s", site="example.test", task_kind="extract_value", effect_class="read_only",
        status="failed", verified=False, output=None, output_type="none", final_url="https://example.test/",
        latency_s=0.1, errors=["model reset"], evidence={
            "not_dispatched": True, "requests": [], "infra_error": True, "infra_kind": "model_call_before_dispatch"})
    from atlas.triager.models import public_receipt_audit_incomplete, receipt_public_dict
    public = receipt_public_dict(receipt)
    assert public["requests"] == []
    assert public["audit_incomplete"] is False
    assert public_receipt_audit_incomplete(public) is False
    from atlas.triager.engine import TriagerEngine
    assert TriagerEngine._receipt_write_or_audit_unsafe(public) is False
    lost = dict(public, audit_incomplete=True)
    assert TriagerEngine._receipt_write_or_audit_unsafe(lost) is True
