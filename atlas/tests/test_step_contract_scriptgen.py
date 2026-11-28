"""Contract-aware script generation, typed answers, safer reuse, and session forwarding tests."""

import json
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import pytest

from atlas import automap
from atlas import contract
from atlas import scriptgen as sg
from atlas import drift


def llm_payload(payload):
    return {"json": payload, "text": json.dumps(payload), "usd": 0.0, "latency_s": 0.0}


def run_res(answer="ready", **kw):
    res = {
        "answer": answer,
        "final_url": "https://example.test/",
        "final_text": "ready on the page",
        "full_text": "ready on the page",
        "final_title": "Example",
        "final_links": [],
        "requests": [],
        "console_errors": [],
        "evidence": [],
        "downloads": [],
        "run_s": 0.01,
    }
    res.update(kw)
    return res


def install_writer_run(monkeypatch, run_results, writer_payloads=None):
    """Install a deterministic writer/verifier/browser triple for solve_script."""
    calls, runs = {"write": [], "verify": []}, []

    def fake_llm(model, system, user, **kw):
        if system == sg.WRITER:
            calls["write"].append(user)
            payload = writer_payloads[len(calls["write"]) - 1] if writer_payloads else {
                "shape": "readiness", "params": {},
                "code": 'def run(page, params):\n    return "ready"',
            }
            return llm_payload(payload)
        if system == sg.VERIFIER:
            calls["verify"].append(user)
            return llm_payload({"verdict": "pass", "answer_span": "ready", "reason": "grounded"})
        raise AssertionError("unexpected prompt")

    def fake_run_script(path, **kw):
        runs.append(kw)
        return run_results[len(runs) - 1] if len(runs) <= len(run_results) else run_results[-1]

    monkeypatch.setattr(sg, "OUT", Path(tempfile.mkdtemp()))
    monkeypatch.setattr(sg.llm, "call", fake_llm)
    monkeypatch.setattr(sg, "run_script", fake_run_script)
    monkeypatch.setattr(sg.store, "get", lambda site: {"site": site, "base_url": "https://example.test/", "version": 1, "templates": [], "pages": [], "links": [], "connectors": [], "site_actions": []})
    monkeypatch.setattr(sg, "map_context", lambda *a, **k: "map context")
    monkeypatch.setattr(sg.store, "save_shape", lambda *a, **k: "shape-key")
    monkeypatch.setattr(sg.store, "index_task", lambda *a, **k: True)
    return calls, runs


def test_solve_step_maps_contract_receipt_and_preserves_step_fields(monkeypatch):
    seen = {}

    def fake_solve(task, model, **kw):
        seen.update(task=task, model=model, kw=kw)
        return {"answer": "ready", "ok_run": True, "verified": True, "errors": [], "shots": 1,
                "reuse": None, "timing_s": {"total": 0.1}, "last_run": run_res()}

    monkeypatch.setattr(sg, "solve_script", fake_solve)
    spec = {"task": "Read the status", "site": "example.test", "start_url": "https://example.test/",
            "id": "step-1", "task_kind": "extract_value", "session_id": "sess-1",
            "output_schema": {"type": "string"}}
    receipt = sg.solve_step(spec, "model-x", max_writes=2, verify_model="verifier-x", reuse=False)
    assert isinstance(receipt, contract.ExecutionReceipt)
    assert receipt.status == "ok"
    assert receipt.output == "ready"
    assert receipt.session_id == "sess-1"
    assert seen["task"]["session_id"] == "sess-1"
    assert seen["kw"]["max_writes"] == 2
    assert seen["kw"]["reuse"] is False


def test_policy_gate_fails_closed_before_model_browser_or_automap(monkeypatch):
    forbidden = []
    monkeypatch.setattr(sg.llm, "call", lambda *a, **k: forbidden.append("llm"))
    monkeypatch.setattr(sg, "execute", lambda *a, **k: forbidden.append("browser"))
    monkeypatch.setattr(automap, "ensure_map", lambda *a, **k: forbidden.append("automap"))
    monkeypatch.setattr(sg.store, "get", lambda site: None)
    task = {"task": "Buy the book", "site": "example.test", "start_url": "https://example.test/",
            "id": "buy", "effect_class": "external_commit", "approved_commit": False}
    out = sg.solve_script(task, "model")
    assert out["blocked_policy"] is True
    assert out["shots"] == out["llm_calls"] == 0
    assert forbidden == []
    assert "POLICY_BLOCKED: external_commit" in out["errors"][0]


def test_session_writer_verifier_prompts_and_execute_forwarding(monkeypatch):
    calls, runs = install_writer_run(monkeypatch, [run_res()])
    task = {"task": "Read the current cart state", "site": "example.test", "start_url": "https://example.test/",
            "id": "cart", "session_id": "sess-live"}
    out = sg.solve_script(task, "model", reuse=True)
    assert out["verified"] is True
    assert runs[0]["session_id"] == "sess-live"
    assert runs[0]["effect_class"] == "read_only"
    assert "Persistent browser session" in calls["write"][0]
    assert "Persistent browser session" in calls["verify"][0]
    assert out["reuse"] is None  # live-session steps never replay stateless shapes


def test_mutation_side_effect_refuses_blind_retry(monkeypatch):
    bad = run_res(answer="not on page", final_text="nothing useful",
                  requests=[{"method": "POST", "url": "https://example.test/cart"}])
    calls, runs = install_writer_run(monkeypatch, [bad])
    task = {"task": "Add one pencil to the cart", "site": "example.test", "start_url": "https://example.test/",
            "id": "mut", "task_kind": "mutate", "effect_class": "session_write", "allow_mutation_retry": False}
    out = sg.solve_script(task, "model", max_writes=3, reuse=False)
    assert len(runs) == 1
    assert len(calls["write"]) == 1
    assert out["verified"] is False
    assert "mutation side effect already observed; refusing blind retry" in out["errors"][-1]


def test_records_grounding_schema_hrefs_postcondition_and_legacy_behavior():
    page = "Name Alpha Beta Alpha detail"
    links = [("Alpha detail", "https://example.test/items/alpha"), ("Beta detail", "https://example.test/items/beta")]
    records = [{"name": "Alpha", "url": "/items/alpha"}, {"name": "Beta", "url": "https://example.test/items/beta"}]
    spec = contract.StepSpec.from_task({
        "task": "List items", "site": "example.test", "start_url": "https://example.test/", "id": "records",
        "task_kind": "extract_records",
        "output_schema": {"fields": ["name", "url"], "min_items": 2, "max_items": 2},
        "postcondition": {"url_contains": "/items", "text_contains": "detail"},
    })
    res = run_res(answer=records, final_url="https://example.test/items", final_text=page,
                  full_text=page, final_links=links)
    assert sg.grounding(res, "example.test", spec) is None
    assert sg.grounding(res, "example.test") is None  # record lists are valid typed output even for legacy callers
    missing_post = {**res, "final_text": "Alpha Beta only", "full_text": "Alpha Beta only"}
    assert "postcondition text_contains" in sg.grounding(missing_post, "example.test", spec)
    assert sg.grounding({**res, "answer": []}, "example.test", spec) == "empty answer"


def test_list_answer_helpers_do_not_flatten_or_crash():
    records = [{"name": "Alpha", "count": 2}, {"name": "Beta", "count": 3}]
    cleaned = sg.clean_answer(records)
    assert cleaned == [{"name": "Alpha", "count": "2"}, {"name": "Beta", "count": "3"}]
    assert json.loads(sg._show(cleaned))[0]["name"] == "Alpha"
    assert sg.answer_sig(cleaned) == {"records": True, "fields": ["count", "name"], "count": 2}
    assert sg.answer_fix(records, cleaned)["verify_always"] is True
    assert sg.answer_fix(cleaned, cleaned)["verify_always"] is False
    assert sg.sig_mismatch({"records": True, "fields": ["count", "name"]}, cleaned, False) is None
    assert sg.sig_mismatch({"records": True, "fields": ["other"]}, cleaned, False)
    res = run_res(answer=cleaned)
    sg.apply_quote(res, {"answer_span": "Alpha"})
    assert res["answer"] == cleaned
    assert sg.answer_window({**res, "final_text": "x" * 5000 + " Alpha Beta"}, limit=100) != ""


def test_argmin_argmax_computation_is_grounded():
    evidence = [
        {"label": "Alpha price", "quote": "Alpha $8", "url": "https://example.test/", "value": 8, "label_verified": True, "snippet": "Alpha $8"},
        {"label": "Beta price", "quote": "Beta $12", "url": "https://example.test/", "value": 12, "label_verified": True, "snippet": "Beta $12"},
    ]
    res = run_res(answer="Alpha price", final_text="catalog", full_text="catalog", evidence=evidence,
                  computation={"op": "argmin", "evidence_indices": [0, 1], "unit": "$", "precision": 2,
                               "computed_value": {"label": "Alpha price", "value": "8"}, "formatted": "Alpha price"})
    assert sg.computation_error(res, "example.test") is None
    assert sg.grounding(res, "example.test") is None
    res["answer"] = "Beta price"
    res["computation"] = {**res["computation"], "op": "argmax", "computed_value": {"label": "Beta price", "value": "12"}, "formatted": "Beta price"}
    assert sg.computation_error(res, "example.test") is None


def test_matcher_accepts_repeated_clean_slot_but_still_rejects_cue_change():
    hit = {"key": "k", "shape": "documentation role", "slots": {"entity": "SQLite"},
           "example_task": "What role does SQLite play in a database?"}
    task = {"task": "What role does SQLite play when SQLite is used as a database?"}
    got, params, _ = sg._check_match(task, [hit], {"key": "k", "params": {"entity": "SQLite"}})
    assert got is hit and params == {"entity": "SQLite"}
    changed = {"task": "What role does SQLite not play when SQLite is used as a database?"}
    got, _, why = sg._check_match(changed, [hit], {"key": "k", "params": {"entity": "SQLite"}})
    assert got is None and "comparison/polarity cues" in why


def test_intent_candidate_rejects_fixed_hijack_and_zero_slot_new_values(monkeypatch):
    task = {"task": "How much is in the cart for Germany?", "site": "example.test"}
    fixed_shape = {"example_task": "How much is in the cart for Portugal?", "slots": {},
                   "fixed": {"country_1": "Portugal"}}
    assert drift.intent_candidate(task, "example.test", [fixed_shape])[0] is None
    zero_slot = {"example_task": "What does error code 404 mean?", "slots": {}, "fixed": {}}
    new_value_task = {"task": "Please explain what error code 500 means", "site": "example.test"}
    assert drift.intent_candidate(new_value_task, "example.test", [zero_slot])[0] is None


def test_real_chromium_extract_records_and_href_grounding(tmp_path, monkeypatch):
    pytest.importorskip("playwright.sync_api")
    html = """<!doctype html><title>Items</title><main>
      <div class='item'><a class='name' href='/items/alpha'>Alpha</a><span class='price'>$8</span></div>
      <div class='item'><a class='name' href='/items/beta'>Beta</a><span class='price'>$12</span></div>
    </main>"""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = html.encode()
            self.send_response(200)
            self.send_header("content-type", "text/html")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host = f"127.0.0.1:{server.server_port}"
    url = f"http://{host}/items"
    try:
        code = (f"def run(page, params):\n"
                f"    goto(page, {url!r})\n"
                f"    rows = []\n"
                f"    for item in page.locator('.item').all():\n"
                f"        rows.append({{'name': item.locator('.name').inner_text(),\n"
                f"                     'url': item.locator('.name').get_attribute('href'),\n"
                f"                     'price': item.locator('.price').inner_text()}})\n"
                f"    return rows\n")
        monkeypatch.setattr(sg, "OUT", tmp_path)
        path = sg.write_file(host, "list items", code, 1)
        res = sg.execute(path, key=host)
        assert res.get("error") is None
        spec = contract.StepSpec.from_task({
            "task": "List the items", "site": host, "start_url": url, "id": "fixture-records",
            "task_kind": "extract_records",
            "output_schema": {"fields": ["name", "url", "price"], "min_items": 2, "max_items": 2},
        })
        assert isinstance(res["answer"], list) and len(res["answer"]) == 2
        assert sg.grounding(res, host, spec) is None
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
