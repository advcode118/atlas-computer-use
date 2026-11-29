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


def install_writer_run(monkeypatch, run_results, writer_payloads=None, verifier_payloads=None):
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
            payload = verifier_payloads[len(calls["verify"]) - 1] if verifier_payloads else {
                "verdict": "pass", "answer_span": "ready", "reason": "grounded"}
            return llm_payload(payload)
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
    assert "mutating step already executed in the browser; refusing retry" in out["errors"][-1]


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
    assert sg.answer_fix(cleaned, cleaned)["verify_always"] is True
    assert sg.sig_mismatch({"records": True, "fields": ["count", "name"]}, cleaned, False) is None
    assert sg.sig_mismatch({"records": True, "fields": ["other"]}, cleaned, False)
    res = run_res(answer=cleaned)
    sg.apply_quote(res, {"answer_span": "Alpha"})
    assert res["answer"] == cleaned
    assert sg.answer_window({**res, "final_text": "x" * 5000 + " Alpha Beta"}, limit=100) != ""


def test_check_params_preserves_json_serializable_nonstring_fixed_values():
    code = (
        "def run(page, params):\n"
        "    fields = params['fields']\n"
        "    count = params.get('row_count')\n"
        "    query = params['query']\n"
        "    missing = params['missing']\n"
        "    return {'fields': fields, 'count': count, 'query': query, 'missing': missing}"
    )
    params = {
        "fields": ["name", "url"],
        "row_count": 3,
        "query": "hdmi cable",
        "missing": "not in the task",
        "unused": "hdmi cable",
        "flag": True,
        "config": {"timeout": 2.5},
        "bad": object(),
        "none": None,
        "empty": "  ",
        42: "non-string key",
    }
    kept, fixed = sg.check_params(code, params, "Extract 3 fields for hdmi cable")
    assert kept == {"query": "hdmi cable"}
    assert fixed["fields"] == ["name", "url"]
    assert fixed["row_count"] == 3
    assert fixed["missing"] == "not in the task"
    assert fixed["unused"] == "hdmi cable"  # verbatim, but never read by the code
    assert fixed["flag"] is True and fixed["config"] == {"timeout": 2.5}
    assert not {"bad", "none", "empty", 42} & set(fixed)

    shaped = sg.fix_shape("extract {fields} rows {row_count} for {query}", fixed)
    assert "{fields}" not in shaped and "{row_count}" not in shaped
    sg.slot_literals(code, {**fixed, **kept})
    sg.hardcoded_values("", "fields = ['name']", fixed)
    sg._norm_params(fixed)


def test_answer_window_uses_word_boundaries_before_and_inside_the_page():
    base = "getting started interface"
    final_text = base + " " + "filler " * 80 + "GET Int reference"
    res = {"answer": "GET", "final_text": final_text, "full_text": ""}
    for answer in ("GET", "Int"):
        window = sg.answer_window({**res, "answer": answer}, limit=len(base))
        assert window and "GET Int reference" in window
    visible = {"answer": "GET", "final_text": "GET reference " + "filler " * 100, "full_text": ""}
    assert sg.answer_window(visible, limit=5) == ""


def test_task_window_surfaces_the_relevant_section_of_a_long_page_to_verify(monkeypatch):
    filler = "lorem ipsum dolor sit amet " * 1200
    section = ("flux capacitor adapter calibration fails with FluxCalibrationError when the adapter "
               "raise logic detects bad calibration")
    page = filler[:18000] + section + filler[18000:30000]
    res = run_res(answer="FluxCalibrationError", final_text=page, full_text="")
    task_text = "What exception does the flux capacitor adapter raise when calibration fails?"
    window = sg.task_window(res, task_text, 12000)
    assert "Most task-relevant page excerpt" in window
    assert "FluxCalibrationError" in window and "adapter raise logic" in window

    prompts = []

    def fake_llm(model, system, user, **kw):
        prompts.append(user)
        return llm_payload({"verdict": "pass", "answer_span": "FluxCalibrationError", "reason": "shown"})

    monkeypatch.setattr(sg.llm, "call", fake_llm)
    task = {"task": task_text, "site": "example.test", "start_url": "https://example.test/", "id": "long-page"}
    verdict = sg._verify(task, res, "model", lambda *a: None, {"errors": []}, "test")
    assert verdict["verdict"] == "pass"
    assert "Most task-relevant page excerpt" in prompts[0]
    assert "adapter raise logic" in prompts[0]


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


def test_mutating_verifier_rejection_executes_only_once_even_with_post(monkeypatch):
    res = run_res(answer="ready", requests=[{"method": "POST", "url": "https://example.test/cart"}])
    calls, runs = install_writer_run(
        monkeypatch, [res],
        verifier_payloads=[{"verdict": "fail", "reason": "confirmation missing", "next": "check the cart"}])
    task = {"task": "Add one pencil to the cart", "site": "example.test", "start_url": "https://example.test/",
            "id": "mut-verifier", "task_kind": "mutate", "effect_class": "session_write",
            "allow_mutation_retry": False}
    out = sg.solve_script(task, "model", max_writes=3, reuse=False)
    assert len(runs) == len(calls["write"]) == len(calls["verify"]) == 1
    assert out["verified"] is False
    assert "mutating step already executed in the browser" in out["errors"][-1]


def test_mutating_ast_guard_rejection_may_retry_before_any_browser_execution(monkeypatch):
    bad_code = "import os\ndef run(page, params):\n    return os.getcwd()"
    writers = [
        {"shape": "write", "params": {}, "code": bad_code},
        {"shape": "write", "params": {}, "code": 'def run(page, params):\n    return "ready"'},
    ]
    calls, runs = install_writer_run(monkeypatch, [run_res(answer="not there", final_text="nothing")],
                                     writer_payloads=writers)
    task = {"task": "Add one pencil to the cart", "site": "example.test", "start_url": "https://example.test/",
            "id": "mut-guard", "task_kind": "mutate", "effect_class": "session_write",
            "allow_mutation_retry": False}
    out = sg.solve_script(task, "model", max_writes=3, reuse=False)
    assert len(calls["write"]) == 2  # the first attempt never reached the browser
    assert len(runs) == 1
    assert out["verified"] is False


@pytest.mark.parametrize("extra", [
    {"session_id": "sess-1"},
    {"task_kind": "mutate", "effect_class": "session_write", "allow_mutation_retry": False},
])
def test_stateful_and_mutating_successes_never_enter_reuse_cache(monkeypatch, extra):
    install_writer_run(monkeypatch, [run_res()])
    saved, indexed = [], []
    monkeypatch.setattr(sg.store, "save_shape", lambda *a, **k: saved.append((a, k)) or "shape-key")
    monkeypatch.setattr(sg.store, "index_task", lambda *a, **k: indexed.append((a, k)) or True)
    task = {"task": "Read the status", "site": "example.test", "start_url": "https://example.test/",
            "id": "stateful", **extra}
    out = sg.solve_script(task, "model", reuse=True)
    assert out["verified"] is True
    assert saved == indexed == []


def test_stateful_solve_does_not_consult_host_intent_before_automap(monkeypatch):
    install_writer_run(monkeypatch, [run_res()])
    monkeypatch.setattr(sg.store, "get", lambda site: None)

    def no_intent(*args):
        raise AssertionError("host intent must not run for a stateful step")

    monkeypatch.setattr(drift, "intent_candidate", no_intent)
    mapped = {"site": "example.test", "base_url": "https://example.test/", "version": 1,
              "templates": [], "pages": [], "links": [], "connectors": [], "site_actions": []}
    monkeypatch.setattr(automap, "ensure_map", lambda site, start: (mapped, {"mapped": True}))
    task = {"task": "Read the status", "site": "example.test", "start_url": "https://example.test/",
            "id": "stateful-host", "session_id": "sess-1"}
    assert sg.solve_script(task, "model", reuse=True)["verified"] is True


def test_extract_records_rejects_scalar_and_extract_value_rejects_list():
    spec = contract.StepSpec.from_task({"task": "List items", "site": "example.test", "id": "r",
                                        "task_kind": "extract_records"})
    why = sg.grounding(run_res(answer="Alpha", final_text="Alpha", full_text="Alpha"), "example.test", spec)
    assert why == "extract_records task must return a list of record dicts, got str"
    value_spec = contract.StepSpec.from_task({"task": "Read one value", "site": "example.test", "id": "v",
                                              "task_kind": "extract_value"})
    why = sg.grounding(run_res(answer=[{"name": "Alpha"}], final_text="Alpha", full_text="Alpha"),
                       "example.test", value_spec)
    assert why == "extract_value task must return a single value, not list"


def test_extract_records_schema_count_bounds_are_stored_in_the_reuse_signature(monkeypatch):
    rows = [{"name": "Alpha"}, {"name": "Beta"}]
    install_writer_run(monkeypatch, [run_res(answer=rows, final_text="Alpha Beta", full_text="Alpha Beta")])
    saved = []
    monkeypatch.setattr(sg.store, "save_shape", lambda *a, **k: saved.append((a, k)) or "shape-key")
    task = {"task": "List items", "site": "example.test", "start_url": "https://example.test/",
            "id": "records-bounds", "task_kind": "extract_records",
            "output_schema": {"fields": ["name"], "min_items": 2, "max_items": 2}}
    assert sg.solve_script(task, "model", reuse=False)["verified"] is True
    sig = saved[0][0][5]
    assert sig["min_count"] == sig["max_count"] == 2


def test_record_answers_stay_excluded_from_http_compile(monkeypatch):
    monkeypatch.setattr(sg.store, "compiled_for", lambda *a, **k: None)
    monkeypatch.setattr(sg.compiled, "build", lambda *a, **k: pytest.fail("record answers must not compile"))
    res = run_res(answer=[{"name": "Alpha"}], requests=[])
    sg.maybe_compile("example.test", "List items", "unused.py", res, wait=True)


def test_record_signature_checks_every_row_and_count_bounds():
    sig = {"records": True, "fields": ["count", "name"], "count": 2, "min_count": 2}
    good = [{"name": "Alpha", "count": "2"}, {"name": "Beta", "count": "3"}]
    assert sg.sig_mismatch(sig, good, exact=True) is None
    bad_row = [good[0], {"name": "Beta"}]
    assert "record 1 fields changed" in sg.sig_mismatch(sig, bad_row, exact=True)
    assert "record 1 is not a dict" in sg.sig_mismatch(sig, [good[0], "Beta"], exact=True)
    assert "non-string field name" in sg.sig_mismatch(sig, [good[0], {"name": "Beta", 1: "3"}], exact=True)
    assert "fewer than the verified minimum" in sg.sig_mismatch(sig, good[:1], exact=True)
    many = good * 3
    assert "record count 6 outside" in sg.sig_mismatch({"records": True, "fields": ["count", "name"], "count": 2},
                                                       many, exact=True)


def test_http_replay_skips_side_effect_postcondition_and_passes_spec_to_reuse_check(monkeypatch):
    task = {"task": "Read the status", "site": "example.test", "id": "http-contract"}
    ix = {"key": "shape-key", "params": {}, "answer_sig": {}, "shape_code_sha": "sha", "shape_map_version": 1}
    side_effect = contract.StepSpec.from_task({**task, "postcondition": {"require_side_effect": True}})
    monkeypatch.setattr(sg.store, "compiled_for", lambda *a, **k: pytest.fail("compiled replay must not be read"))
    assert sg._http_replay(task, "example.test", {}, ix, {"errors": []}, lambda *a: None,
                           spec=side_effect) is None

    spec = contract.StepSpec.from_task({**task, "postcondition": {"url_contains": "/status"}})
    captured = {}
    monkeypatch.setattr(sg.store, "binding_sha", lambda *a, **k: "binding")
    monkeypatch.setattr(sg.store, "compiled_for", lambda *a, **k: {"uses": 0})
    monkeypatch.setattr(sg.compiled, "replay", lambda cx: run_res())

    def checking_reuse(res, site, m, entry, **kw):
        captured["spec"] = kw.get("spec")
        return "postcondition url_contains failed"

    monkeypatch.setattr(sg, "reuse_check", checking_reuse)
    out = {"errors": []}
    assert sg._http_replay(task, "example.test", {}, ix, out, lambda *a: None, spec=spec) is None
    assert captured["spec"] is spec
    assert "postcondition url_contains failed" in out["errors"][0]


def test_patch_repair_enforces_postcondition_spec_and_mutating_no_retry(monkeypatch, tmp_path):
    task = {"task": "Read the status", "site": "example.test", "id": "patch-contract"}
    spec = contract.StepSpec.from_task({**task, "postcondition": {"url_contains": "/status"}})
    source = tmp_path / "old.py"
    source.write_text('def run(page, params):\n    return "ready"')
    entry = {"key": "shape-key", "path": str(source), "fixed": {}, "answer_sig": {}}
    monkeypatch.setattr(drift, "numbered_steps", lambda code: "1: run")
    monkeypatch.setattr(drift, "apply_patch", lambda code, edits: code)
    monkeypatch.setattr(sg.llm, "call", lambda *a, **k: llm_payload({"edits": [{"op": "replace", "line": 1, "code": "x"}]}))
    monkeypatch.setattr(sg, "OUT", tmp_path)
    captured = {}

    def checking_reuse(res, site, m, entry, **kw):
        captured["spec"] = kw.get("spec")
        return "postcondition url_contains failed"

    monkeypatch.setattr(sg, "reuse_check", checking_reuse)
    errors = []
    got = sg.patch_repair(task, "example.test", {}, entry, {}, run_res(), "stale", "model", None,
                          lambda *a: None, run_fn=lambda p, pa: run_res(), errors=errors, spec=spec)
    assert got is None
    assert captured["spec"] is spec
    assert "patched run: postcondition url_contains failed" in errors

    mutating = contract.StepSpec.from_task({**task, "task_kind": "mutate", "effect_class": "session_write",
                                            "allow_mutation_retry": False})
    errors = []
    assert sg.patch_repair(task, "example.test", {}, entry, {}, run_res(), "stale", "model", None,
                           lambda *a: None, run_fn=lambda p, pa: pytest.fail("must not execute"),
                           errors=errors, spec=mutating) is None
    assert errors == ["patch skipped: a mutating step may not execute a second browser run"]


def test_patch_repair_new_value_shape_uses_nonexact_signature_checks(monkeypatch, tmp_path):
    source = tmp_path / "old.py"
    source.write_text('def run(page, params):\n    return "rune"', encoding="utf-8")
    sig = {**sg.answer_sig("rune"), "fix": {"wrap": None, "verify_always": True}}
    entry = {"key": "shape-key", "path": str(source), "fixed": {}, "answer_sig": sig}
    monkeypatch.setattr(drift, "numbered_steps", lambda code: "1: run")
    monkeypatch.setattr(drift, "apply_patch",
                        lambda code, edits: 'def run(page, params):\n    return params["name"]')
    monkeypatch.setattr(sg.llm, "call",
                        lambda *a, **k: llm_payload({"edits": [{"op": "replace", "step": 1, "code": "x"}]}))
    monkeypatch.setattr(sg, "OUT", tmp_path)
    monkeypatch.setattr(sg, "_verify", lambda *a, **k: {"verdict": "pass", "answer_span": "i64"})
    exact_calls = []
    original_verified_sig_check = sg.verified_sig_check

    def checking_reuse(*args, **kw):
        exact_calls.append(("reuse", kw["exact"]))
        return None

    def checking_verified_sig(entry, answer, exact):
        exact_calls.append(("verified", exact))
        return original_verified_sig_check(entry, answer, exact)

    monkeypatch.setattr(sg, "reuse_check", checking_reuse)
    monkeypatch.setattr(sg, "verified_sig_check", checking_verified_sig)
    res = run_res(answer="i64", final_text="The type is i64", full_text="The type is i64")
    got = sg.patch_repair({"task": "What type is i64?", "site": "example.test", "id": "new-value"},
                          "example.test", None, entry, {}, res, "stale", "model", None,
                          lambda *a: None, run_fn=lambda p, pa: res, errors=[], shared=False)
    assert got is not None
    assert exact_calls == [("reuse", False), ("verified", False)]
    assert sg.sig_mismatch(sig, "i64", exact=True)
    assert sg.sig_mismatch(sig, "i64", exact=False) is None


def test_stateful_slot_literals_do_not_waste_a_rewrite(monkeypatch):
    code = "def run(page, params):\n    marker = 'Alpha'\n    return params['item']"
    writer = {"shape": "status of {item}", "params": {"item": "Alpha"}, "code": code}
    calls, runs = install_writer_run(monkeypatch, [run_res()], writer_payloads=[writer])
    task = {"task": "Read the status for Alpha", "site": "example.test", "start_url": "https://example.test/",
            "id": "stateful-literal", "session_id": "sess-1"}
    out = sg.solve_script(task, "model", max_writes=2, reuse=False)
    assert out["verified"] is True
    assert len(calls["write"]) == len(runs) == 1  # session state is never reused, so the rewrite gate is skipped


def test_general_writer_matcher_and_mutate_prompt_clarity():
    assert ("Make scripts robust to new params values: normalize whitespace/case and match by key terms from params "
            "(not brittle full-sentence literal matches), and put every varying target item/phrase/identifier in "
            "params so similar tasks reuse the script directly.") in sg.WRITER
    assert ("If a saved shape asks the same kind of lookup/extraction on the same page/site for a different target "
            "item, option, command, type, or description, match it and copy the new slot value(s) verbatim from "
            "the new task.") in sg.MATCHER
    spec = contract.StepSpec.from_task({"task": "Set the date", "site": "example.test", "id": "date",
                                        "task_kind": "mutate"})
    assert ("For native <input type='date'> fields use .fill('YYYY-MM-DD') directly (not pick_date); prefer "
            "accessible role/label/placeholder locators and wait for the visible updated state before reading "
            "the return value.") in sg._contract_prompt(spec)


def test_repeated_slot_fallback_rejects_duplicate_values_for_distinct_slots():
    hit = {"key": "compare", "shape": "compare {a} and {b}", "slots": {"a": "Rome", "b": "Milan"},
           "example_task": "Compare Rome and Milan"}
    task = {"task": "Compare Rome and Milan"}
    got, _, why = sg._check_match(task, [hit], {"key": "compare", "params": {"a": "Rome", "b": "Rome"}})
    assert got is None
    assert why == "slot values overlap or are not distinct in the task"
    got, params, _ = sg._check_match(task, [hit], {"key": "compare", "params": {"a": "Rome", "b": "Milan"}})
    assert got is hit and params == {"a": "Rome", "b": "Milan"}


def test_moved_host_remap_survives_concurrent_shape_save_miss(monkeypatch, tmp_path):
    install_writer_run(monkeypatch, [run_res()])
    monkeypatch.setattr(sg.store, "get", lambda site: None)
    monkeypatch.setattr(automap, "ensure_map", lambda *a, **k: pytest.fail("host intent should answer first"))
    monkeypatch.setattr(sg.store, "save_shape", lambda *a, **k: None)  # a concurrent re-map wins the race
    source = tmp_path / "source.py"
    code = 'def run(page, params):\n    return "ready"'
    source.write_text(code)
    entry = {"key": "old-key", "path": str(source), "shape": "readiness", "fixed": {},
             "slots": {"thing": "ready"}, "answer_sig": {}, "template": None}
    monkeypatch.setattr(drift, "intent_candidate", lambda *a: (entry, {}, "host", "old.example"))
    monkeypatch.setattr(drift, "preflight", lambda *a: (True, {"fingerprint"}, None))
    monkeypatch.setattr(drift, "retarget", lambda c, src, dst: c)
    task = {"task": "Read the status", "site": "example.test", "start_url": "https://example.test/",
            "id": "moved-host"}
    out = sg.solve_script(task, "model", reuse=True)
    assert out["verified"] is True
    assert out["reuse"] == "intent_host"


def test_exact_cache_start_url_mismatch_falls_through_and_indexes_new_start(monkeypatch, tmp_path):
    install_writer_run(monkeypatch, [run_res()])
    indexed = []
    monkeypatch.setattr(sg.store, "index_task",
                        lambda site, text, key, params, sig, **kw: indexed.append(sig) or True)
    alpha = "https://example.test/get?foo=alpha"
    beta = "https://example.test/get?foo=beta"
    cached = tmp_path / "cached.py"
    cached.write_text("def run(page, params):\n    return 'alpha'", encoding="utf-8")
    ix = {"key": "shape-key", "shape": "readiness", "params": {}, "path": str(cached), "fixed": {},
          "answer_sig": {"_start_url": alpha}, "template": None}
    monkeypatch.setattr(sg.store, "indexed_task", lambda site, text: ix)
    monkeypatch.setattr(sg.store, "shapes_for", lambda site: [])

    task = {"task": "Read the echoed value", "site": "example.test", "start_url": beta, "id": "exact-start"}
    out = sg.solve_script(task, "model", reuse=True, legacy=False)

    assert out["verified"] is True
    assert out["reuse"] is None
    assert out["llm_calls"] == 2  # a wrong-start exact hit would have used zero model calls
    assert indexed and indexed[0]["_start_url"] == beta
    assert sg.sig_mismatch(indexed[0], "ready", exact=True) is None


def test_reachable_untemplated_site_solves_mapless_and_reuses_live_shape(monkeypatch):
    writer = {
        "shape": "status of {item}",
        "params": {"item": "Alpha"},
        "code": "def run(page, params):\n    return params['item']",
    }
    calls, runs = install_writer_run(monkeypatch, [run_res()], writer_payloads=[writer])
    monkeypatch.setenv("ATLAS_INTENT", "0")
    monkeypatch.setenv("ATLAS_HTTP", "0")
    monkeypatch.setattr(sg.store, "get", lambda site: None)
    info = {"mapped": False, "external": None,
            "error": "mapped, but no template had anything usable (map kept as candidate)",
            "cost": 0.0, "no_usable_templates": True}
    automap_calls = []
    monkeypatch.setattr(automap, "ensure_map",
                        lambda site, start: automap_calls.append((site, start)) or (None, dict(info)))
    saved = []
    monkeypatch.setattr(sg.store, "save_shape", lambda *a, **k: saved.append((a, k)) or "shape-key")
    monkeypatch.setattr(sg.store, "shape_used", lambda *a, **k: None)
    monkeypatch.setattr(sg.store, "index_task", lambda *a, **k: True)
    first_task = {"task": "Read the status for Alpha", "site": "example.test",
                  "start_url": "https://example.test/status", "id": "mapless-first"}

    first = sg.solve_script(first_task, "model", reuse=False)

    assert first["verified"] is True and len(calls["write"]) == 1
    assert "No active map" in calls["write"][0]
    assert saved and saved[0][1]["live_verified"] is True
    args, _ = saved[0]
    shape_entry = {"key": "shape-key", "shape": args[1], "template": args[2], "slots": args[3],
                   "path": args[4], "answer_sig": args[5], "example_task": first_task["task"],
                   "fixed": args[7] or {}}
    indexed_calls, shape_calls = [], []
    monkeypatch.setattr(sg.store, "indexed_task",
                        lambda site, text: indexed_calls.append(text) or None)
    monkeypatch.setattr(sg.store, "shapes_for",
                        lambda site: shape_calls.append(site) or [shape_entry])
    monkeypatch.setattr(sg, "template_fill", lambda *a: (None, {}))
    monkeypatch.setattr(sg, "_match", lambda task, shapes, model, spend:
                        (shape_entry, {"item": "Beta"}, "test match"))
    second_task = {"task": "Read the status for Beta", "site": "example.test",
                   "start_url": "https://example.test/status", "id": "mapless-second"}

    second = sg.solve_script(second_task, "model", reuse=True, legacy=False)

    assert second["verified"] is True and second["reuse"] == "shape"
    assert indexed_calls == [second_task["task"]] and shape_calls == ["example.test"]
    assert len(calls["write"]) == 1  # the second task reused the live-verified shape instead of writing again
    assert runs[-1]["params"]["item"] == "Beta"


def test_mapless_fallback_still_stops_for_external_or_automap_off(monkeypatch):
    real_ensure_map = automap.ensure_map
    calls, _ = install_writer_run(monkeypatch, [run_res()])
    monkeypatch.setattr(sg.store, "get", lambda site: None)
    monkeypatch.setattr(automap, "ensure_map", lambda site, start: (None, {
        "mapped": False, "external": "bot_challenge: HTTP 403", "error": None, "cost": 0.0}))
    task = {"task": "Read the status", "site": "example.test", "start_url": "https://example.test/",
            "id": "mapless-external"}
    out = sg.solve_script(task, "model", reuse=False)
    assert out["external"].startswith("bot_challenge") and out["llm_calls"] == out["shots"] == 0

    monkeypatch.setenv("ATLAS_AUTOMAP", "0")
    monkeypatch.setattr(automap, "ensure_map", real_ensure_map)
    out = sg.solve_script({**task, "id": "mapless-off"}, "model", reuse=False)
    assert out["llm_calls"] == out["shots"] == 0
    assert calls["write"] == []


def test_unmapped_signed_in_key_never_falls_through_to_a_writer(monkeypatch):
    calls, runs = install_writer_run(monkeypatch, [run_res()])
    monkeypatch.setattr(sg.store, "get", lambda site: None)
    task = {"task": "Set the demo preference", "site": "example.test#member",
            "start_url": "https://example.test/settings", "id": "signed-unmapped",
            "task_kind": "mutate", "effect_class": "session_write"}
    out = sg.solve_script(task, "model", reuse=True)
    assert out["llm_calls"] == out["shots"] == 0
    assert calls["write"] == [] and runs == []
    assert "no active map for signed-in key" in out["errors"][0]


@pytest.mark.parametrize("extra", [
    {"task_kind": "mutate"},
    {"effect_class": "session_write"},
])
def test_cold_mutating_step_skips_automap_and_still_uses_writer(monkeypatch, extra):
    calls, runs = install_writer_run(monkeypatch, [run_res()])
    monkeypatch.setattr(sg.store, "get", lambda site: None)
    automap_calls, probes = [], []
    monkeypatch.setattr(automap, "ensure_map", lambda *a, **k: automap_calls.append((a, k)))
    monkeypatch.setattr(sg.siteprobe, "probe", lambda *a, **k: probes.append((a, k)))
    task = {"task": "Set the demo cookie", "site": "example.test",
            "start_url": "https://example.test/cookies/set?demo=yes", "id": "cold-mutate", **extra}

    out = sg.solve_script(task, "model", reuse=False)

    assert automap_calls == [] and probes == []
    assert out["automap"] == {"mapped": False, "skipped": "mutating_step"}
    assert len(runs) == 1
    assert out["verified"] is True
    assert "No active map" in calls["write"][0]


@pytest.mark.parametrize("extra", [
    {"task_kind": "extract_records"},
    {"postcondition": {"text_contains": "ready"}},
    {"session_id": "sess-1"},
    {"task_kind": "mutate", "effect_class": "session_write"},
])
def test_legacy_replay_is_blocked_for_step_contracts(monkeypatch, tmp_path, extra):
    install_writer_run(monkeypatch, [run_res()])
    hit = tmp_path / "legacy.py"
    hit.write_text("def run(page):\n    return 'ready'", encoding="utf-8")
    monkeypatch.setattr(sg.store, "indexed_task", lambda site, text: None)
    monkeypatch.setattr(sg.store, "verified_script", lambda site, text: str(hit))
    monkeypatch.setattr(sg.store, "shapes_for", lambda site: [])
    monkeypatch.setattr(sg.siteprobe, "probe", lambda url, **k: {
        "url": url, "status": 200, "title": "", "verdict": "ok", "error": ""})
    task = {"task": "Read the status", "site": "example.test", "start_url": "https://example.test/",
            "id": "legacy-contract", **extra}

    out = sg.solve_script(task, "model", max_writes=1, reuse=True, legacy=True)

    assert str(hit) not in out["scripts"]
    assert out.get("reuse") != "legacy"


def test_legacy_replay_still_allowed_for_plain_extract_value(monkeypatch, tmp_path):
    calls, _ = install_writer_run(monkeypatch, [run_res()])
    hit = tmp_path / "legacy.py"
    hit.write_text("def run(page):\n    return 'ready'", encoding="utf-8")
    monkeypatch.setattr(sg.store, "indexed_task", lambda site, text: None)
    monkeypatch.setattr(sg.store, "verified_script", lambda site, text: str(hit))
    task = {"task": "Read the status", "site": "example.test", "start_url": "https://example.test/",
            "id": "legacy-plain"}

    out = sg.solve_script(task, "model", reuse=True, legacy=True)

    assert out["reuse"] == "legacy"
    assert out["verified"] is True
    assert calls["write"] == []


@pytest.mark.parametrize("extra", [
    {"session_id": "sess-1"},
    {"task_kind": "mutate", "effect_class": "session_write", "allow_mutation_retry": True},
    {"task_kind": "extract_records"},
])
def test_atlas_look_fallback_is_disabled_for_session_mutation_and_records(monkeypatch, extra):
    bad = run_res(answer="missing", final_text="nothing useful", full_text="nothing useful")
    install_writer_run(monkeypatch, [bad])
    monkeypatch.setenv("ATLAS_LOOK", "1")
    monkeypatch.setattr(sg.siteprobe, "probe", lambda url, **k: {
        "url": url, "status": 200, "title": "", "verdict": "ok", "error": ""})
    from atlas import look

    class ForbiddenNavigator:
        def __init__(self, *args, **kwargs):
            raise AssertionError("ATLAS_LOOK launched a fresh browser for a step-contract task")

    monkeypatch.setattr(look, "Navigator", ForbiddenNavigator)
    task = {"task": "Read the status", "site": "example.test", "start_url": "https://example.test/",
            "id": "look-contract", **extra}

    out = sg.solve_script(task, "model", max_writes=1, reuse=False)

    assert out["verified"] is False


def test_automap_no_usable_templates_requires_task_start_url_ok(monkeypatch, tmp_path):
    from atlas import mapper, sites
    monkeypatch.setattr(mapper, "DATA", tmp_path)
    monkeypatch.setattr(sg.store, "get", lambda site: None)
    monkeypatch.setattr(automap, "_FAILED", {})
    site = "multi-seed.test"
    monkeypatch.setitem(sites.SITES, site, sites.auto_config(f"https://{site}/first"))
    probed = []
    monkeypatch.setattr(automap.siteprobe, "probe", lambda url, **k: probed.append(url) or {
        "url": url, "status": 200, "title": "", "verdict": "ok", "error": ""})

    def fake_mapper(s):
        (tmp_path / f"crawl_{s}.json").write_text(json.dumps({
            "pages": [
                {"url": f"https://{s}/first", "requested_url": f"https://{s}/first", "status": 200, "title": ""},
                {"url": f"https://{s}/next", "requested_url": f"https://{s}/next", "status": 503, "title": "Unavailable"},
            ],
            "errors": [],
        }), encoding="utf-8")
        return {"cost": 0.0}

    m, info = automap.ensure_map(site, f"https://{site}/next", mapper=fake_mapper)
    assert m is None
    assert probed == [f"https://{site}/first"]
    assert not info.get("no_usable_templates")
    # Cached hit for /first still sees its own 200 crawl record.
    m_first, info_first = automap.ensure_map(site, f"https://{site}/first", mapper=fake_mapper)
    assert m_first is None and info_first.get("cached") is True
    assert info_first.get("no_usable_templates") is True
    # Foreign requested_url must never satisfy same-host reachability.
    (tmp_path / f"crawl_{site}.json").write_text(json.dumps({
        "pages": [{"requested_url": "https://other.test/first", "status": 200, "title": ""}],
        "errors": [],
    }), encoding="utf-8")
    assert automap._crawl_has_ok_page(site, "https://other.test/first") is False


def test_answer_window_handles_whitespace_heavy_prefix_and_boundary_word_cut():
    raw_ws = (" " * 10000) + ("filler " * 350) + "TARGET_TOKEN appears right here."
    assert len(raw_ws) > 12000
    assert "TARGET_TOKEN" not in raw_ws[:12000]
    res = {"answer": "TARGET_TOKEN", "final_text": raw_ws, "full_text": raw_ws}
    win = sg.answer_window(res, limit=12000)
    assert "TARGET_TOKEN" in win

    # A word split across the raw prefix boundary must not suppress a real word-bounded match later on the page.
    prefix_pad = "a " * 5998 + "x"  # 11997 chars
    split_text = prefix_pad + "Interface" + (" more" * 100) + " scalar Int is signed."
    assert split_text[:12000].endswith("Int")
    res_split = {"answer": "Int", "final_text": split_text, "full_text": split_text}
    win_split = sg.answer_window(res_split, limit=12000)
    assert "scalar Int is signed" in win_split

    # Unicode boundary cut (e.g. café inside caféine) is also trimmed before prefix check.
    uni_pad = "a " * 5998  # 11996 chars
    uni_text = uni_pad + "caféine" + (" more" * 100) + " standalone café here."
    assert uni_text[:12000].endswith("café")
    res_uni = {"answer": "café", "final_text": uni_text, "full_text": uni_text}
    win_uni = sg.answer_window(res_uni, limit=12000)
    assert "standalone café here" in win_uni


def test_mapped_site_try_intent_does_not_cross_host_when_automap_off(monkeypatch, tmp_path):
    install_writer_run(monkeypatch, [run_res()])
    monkeypatch.setenv("ATLAS_AUTOMAP", "0")
    local_script = tmp_path / "local.py"
    local_script.write_text("def run(page, params):\n    return 'other'", encoding="utf-8")
    foreign_script = tmp_path / "foreign.py"
    foreign_script.write_text("def run(page, params):\n    return 'ready'", encoding="utf-8")
    local_shapes = [{
        "key": "local-other", "shape": "different task", "path": str(local_script),
        "slots": {"item": "Beta"}, "fixed": {}, "example_task": "Read Beta price", "answer_sig": {},
    }]
    monkeypatch.setattr(sg.store, "shapes_for", lambda site: local_shapes)
    monkeypatch.setattr(sg.store, "indexed_task", lambda site, text: None)
    all_indexed_called = []
    monkeypatch.setattr(sg.store, "all_indexed", lambda: all_indexed_called.append(True) or [
        {"site": "other.test", "task_key": "Read the status", "shape_key": "k", "params": {}}])
    monkeypatch.setattr(sg, "_match", lambda *a, **k: (None, {}, "no match"))
    monkeypatch.setattr(drift, "preflight", lambda *a: (True, {"fp"}, None))
    task = {"task": "Read the status", "site": "example.test", "start_url": "https://example.test/",
            "id": "mapped-no-cross-host"}

    out = sg.solve_script(task, "model", max_writes=1, reuse=True)

    assert all_indexed_called == []
    assert out.get("reuse") != "intent_host"
    assert out["verified"] is True


def test_off_site_urls_allows_same_site_regex_and_blocks_foreign_regex():
    assert sg.off_site_urls(r're.compile(r"https://coffee-cart\.app(?:/|$)")', "coffee-cart.app") == []
    assert sg.off_site_urls(r're.compile(r"https://www\.example-app\.org/docs(?:/|$)")', "example-app.org") == []
    assert sg.off_site_urls(r're.compile(r"https://evil\.example(?:/|$)")', "coffee-cart.app") != []
    # Userinfo (@) or regex alternation (|) must never smuggle a foreign host past the guard.
    assert sg.off_site_urls('goto(page, "https://coffee-cart.app(x)@evil.example/p")', "coffee-cart.app") != []
    assert sg.off_site_urls(r're.compile(r"https://coffee-cart\.app|evil\.example")', "coffee-cart.app") != []


def test_shape_match_allows_inline_code_tags_nested_slots_and_non_comparison_table_lookups():
    # 1. Nested slot inside another slot ("Style" inside "outline style") resolves uniquely.
    sh_nested = {
        "key": "nested",
        "shape": "class for {category} {description}",
        "slots": {"category": "Style", "description": "outline style"},
        "example_task": "In the table, which class is listed as the Style for outline style?",
    }
    hit, params, _ = sg._check_match(
        {"task": "In the same table, which class is listed as the Style for dash style?"},
        [sh_nested],
        {"key": "nested", "params": {"category": "Style", "description": "dash style"}, "reason": "same table"},
    )
    assert hit is sh_nested and params == {"category": "Style", "description": "dash style"}

    # 2. Inline optional chaining (?), HTML tags (<h2>), and appositive commas pass slot_span_ok.
    sh_code = {"key": "code", "slots": {"example": "x.foo_"},
               "example_task": "Which syntax row has the example x.foo_?"}
    hit, params, _ = sg._check_match(
        {"task": "In the same table, which syntax row has the example x?.foo_?"},
        [sh_code],
        {"key": "code", "params": {"example": "x?.foo_"}, "reason": "same table"},
    )
    assert hit is sh_code and params == {"example": "x?.foo_"}

    sh_tag = {"key": "tag", "slots": {"column": "xl", "row": "Base"},
              "example_task": "What font size is shown in the xl column for the Base row?"}
    hit, params, _ = sg._check_match(
        {"task": "In the same table, what font size is shown in the xl column for the <h2> row?"},
        [sh_tag],
        {"key": "tag", "params": {"column": "xl", "row": "<h2>"}, "reason": "same table"},
    )
    assert hit is sh_tag and params == {"column": "xl", "row": "<h2>"}

    sh_comma = {"key": "comma", "slots": {"description": "exports all variables"},
                "example_task": "Which setting exports all variables?"}
    hit, params, _ = sg._check_match(
        {"task": "In the same table, which setting loads a .env file, if present?"},
        [sh_comma],
        {"key": "comma", "params": {"description": "loads a .env file, if present"}, "reason": "same table"},
    )
    assert hit is sh_comma and params == {"description": "loads a .env file, if present"}

    # 3. Pure equality table lookup allows numeric example ("10") -> text value ("red bold"),
    # while numeric comparison tasks and filter-cue injections stay strictly rejected.
    sh_eq = {"key": "eq", "slots": {"default_value": "10"},
             "example_task": "Which option has the default value 10?"}
    hit, params, _ = sg._check_match(
        {"task": "In the same table, which option has the default value 'red bold'?"},
        [sh_eq],
        {"key": "eq", "params": {"default_value": "red bold"}, "reason": "same table"},
    )
    assert hit is sh_eq and params == {"default_value": "red bold"}

    # Numeric comparison still rejects text substitution and trailing prose.
    sh_cmp = {"key": "cmp", "slots": {"threshold": "10"},
              "example_task": "Which options are above 10?"}
    hit, _, _ = sg._check_match(
        {"task": "Which options are above red bold?"},
        [sh_cmp],
        {"key": "cmp", "params": {"threshold": "red bold"}, "reason": "bad"},
    )
    assert hit is None

    # Filter cue injection via comma still rejected in BOTH _check_match and template_fill.
    hit, _, _ = sg._check_match(
        {"task": "Which setting loads a .env file, excluding defaults?"},
        [sh_comma],
        {"key": "comma", "params": {"description": "loads a .env file, excluding defaults"}, "reason": "bad"},
    )
    assert hit is None
    assert sg.template_fill("Which setting loads a .env file, excluding defaults?", [sh_comma]) == (None, {})

    # Doubling an exclusion cue when example already had one is rejected (multiset check).
    sh_ex1 = {"key": "ex1", "slots": {"description": "loads files excluding cache"},
              "example_task": "Which setting loads files excluding cache?"}
    hit, _, _ = sg._check_match(
        {"task": "Which setting loads files excluding cache, excluding defaults?"},
        [sh_ex1],
        {"key": "ex1", "params": {"description": "loads files excluding cache, excluding defaults"}, "reason": "bad"},
    )
    assert hit is None

    # Count / threshold numeric slots must reject text substitution ("List 10 cities" -> "coastal", "at least 10").
    sh_count = {"key": "cnt", "slots": {"n": "10"}, "example_task": "List 10 cities"}
    assert sg._check_match(
        {"task": "List coastal cities"}, [sh_count],
        {"key": "cnt", "params": {"n": "coastal"}, "reason": "bad"},
    )[0] is None
    sh_atleast = {"key": "ge", "slots": {"n": "10"}, "example_task": "Show items with at least 10 stars"}
    assert sg._check_match(
        {"task": "Show items with at least red bold stars"}, [sh_atleast],
        {"key": "ge", "params": {"n": "red bold"}, "reason": "bad"},
    )[0] is None

    # Overlapping ambiguous slot matches ("A A" in "A A A in blue A A") return None.
    assert sg._slot_spans("A A A in blue A A", {"a": "A A", "b": "blue A A"}) is None

    # Embedded comparisons ("low<score>high") and coordinating ", yet " clauses are rejected by slot_span_ok.
    from atlas.tasktext import slot_span_ok
    assert slot_span_ok("low<score>high", 0, len("low<score>high")) is False
    assert slot_span_ok("uses names, yet skips empty ones", 0, len("uses names, yet skips empty ones")) is False


def test_observe_and_page_text_include_final_inputs():
    res = {"final_url": "https://example.test/", "final_title": "Demo", "final_text": "Enter number:",
           "final_inputs": [["Enter number:", "2"]], "answer": "2"}
    assert "Enter number:: 2" in sg.page_text(res)
    assert "Form input values:\n  Enter number:: 2" in sg.observe_text(res, 6000)


def test_slot_literals_skips_start_url_and_ordinal_tables_but_flags_other_hardcodes():
    code = (
        "def run(page, params):\n"
        "    goto(page, 'https://docs.example.test/config/')\n"
        "    ords = 'first second third fourth fifth'.split()\n"
        "    ords_list = ['first', 'second', 'third']\n"
        "    idx = ords.index(params['ordinal'])\n"
        "    return str(idx + len(ords_list))\n"
    )
    assert sg.slot_literals(
        code, {"ordinal": "first", "section": "config"}, start_url="https://docs.example.test/config/"
    ) == []
    # Literal prose containing ordinal words must NEVER exempt an unrelated hard-coded slot like HDMI.
    prose_hdmi = (
        "def run(page, params):\n"
        "    x = 'first, second and third HDMI'\n"
        "    return x + params['item']\n"
    )
    assert sg.slot_literals(prose_hdmi, {"item": "HDMI"}) == ["first, second and third HDMI"]
    # Distinct query values (?path=hdmi vs ?path=hdmi/) must NOT be exempted by start_url normalization.
    query_diff = (
        "def run(page, params):\n"
        "    goto(page, 'https://example.test/?path=hdmi/')\n"
        "    return params['item']\n"
    )
    assert sg.slot_literals(query_diff, {"item": "hdmi"}, start_url="https://example.test/?path=hdmi") == [
        "https://example.test/?path=hdmi/"
    ]
    # Ordinary #anchor fragment on start_url is ignored when matching goto(page, base_url),
    # while SPA #/ routes remain distinct.
    anchor_code = (
        "def run(page, params):\n"
        "    goto(page, 'https://docs.example.test/http_client.html')\n"
        "    return params['url']\n"
    )
    assert sg.slot_literals(
        anchor_code, {"url": "http client"},
        start_url="https://docs.example.test/http_client.html#relative-urls",
    ) == []
    spa_code = (
        "def run(page, params):\n"
        "    goto(page, 'https://docs.example.test/#/hdmi')\n"
        "    return params['item']\n"
    )
    assert sg.slot_literals(spa_code, {"item": "hdmi"}, start_url="https://docs.example.test/#/") == [
        "https://docs.example.test/#/hdmi"
    ]
    # Adding a #slot fragment when start_url had no fragment must still be flagged.
    added_frag = (
        "def run(page, params):\n"
        "    goto(page, 'https://docs.example.test/config#checksumBehavior')\n"
        "    return params['setting']\n"
    )
    assert sg.slot_literals(
        added_frag, {"setting": "checksumBehavior"}, start_url="https://docs.example.test/config"
    ) == ["https://docs.example.test/config#checksumBehavior"]
    # A non-start URL containing the slot word is still flagged.
    hard_url = (
        "def run(page, params):\n"
        "    goto(page, 'https://docs.example.test/config/hdmi')\n"
        "    return params['item']\n"
    )
    assert sg.slot_literals(hard_url, {"item": "hdmi"}, start_url="https://docs.example.test/config/") == [
        "https://docs.example.test/config/hdmi"
    ]


def test_sig_mismatch_allows_non_unit_punctuation_on_shape_reuse_only():
    assert sg.sig_mismatch(sg.answer_sig("Return null"), "Return []", exact=False) is None
    assert sg.sig_mismatch(sg.answer_sig("Return null"), "Return []", exact=True) is not None
    assert sg.sig_mismatch(sg.answer_sig("28-29 digits"), "~15-17 digits", exact=False) is None
    # Per-edge unit strictness: 15% -> ~20% keeps trailing % while allowing non-unit leading ~.
    assert sg.sig_mismatch(sg.answer_sig("15%"), "~20%", exact=False) is None
    assert sg.sig_mismatch(sg.answer_sig("15%"), "20", exact=False) is not None
    # Currency and unit markers remain strictly enforced even on shape reuse.
    assert sg.sig_mismatch(sg.answer_sig("£51.77"), "51.77", exact=False) is not None
    assert sg.sig_mismatch(sg.answer_sig("$100"), "100", exact=False) is not None
    assert sg.sig_mismatch(sg.answer_sig("#ff6666"), "ff6666", exact=False) is not None
    assert sg.sig_mismatch(sg.answer_sig("1024"), "unknown", exact=False) is not None


def test_check_match_handles_repeated_non_cue_slot_in_example_and_rejects_repeated_cue_slot():
    # "format" appears twice in example ("what format ... Return only the format"), carries no comparison cue.
    sh_rep = {
        "key": "fmt",
        "slots": {"filename": "app.conf", "field": "format"},
        "example_task": "In the comparison table, what format is listed for app.conf? Return only the format.",
    }
    hit, params, _ = sg._check_match(
        {"task": "In the same comparison table, what format is listed for extra.conf? Return only the format."},
        [sh_rep],
        {"key": "fmt", "params": {"filename": "extra.conf", "field": "format"}, "reason": "same table"},
    )
    assert hit is sh_rep and params == {"filename": "extra.conf", "field": "format"}

    # Repeated cue-bearing slot ("first") must NOT fall back to multi-masking.
    sh_cue = {
        "key": "cue",
        "slots": {"ord": "first"},
        "example_task": "Return the first item of the first list.",
    }
    assert sg._check_match(
        {"task": "Return the last item of the first list."},
        [sh_cue],
        {"key": "cue", "params": {"ord": "last"}, "reason": "bad"},
    )[0] is None

    # Masking "cheap" inside "cheapest" must NEVER erase the "min" comparison cue.
    sh_cheap = {
        "key": "cheap",
        "slots": {"tag": "cheap"},
        "example_task": "List the cheapest item tagged cheap",
    }
    assert sg._check_match(
        {"task": "List the item tagged red"},
        [sh_cheap],
        {"key": "cheap", "params": {"tag": "red"}, "reason": "bad"},
    )[0] is None

    # Replacement carrying a new ordering cue ("last title") must also be rejected in the repeated-slot fallback.
    assert sg._check_match(
        {"task": "In the same comparison table, what format is listed for last title? Return only the format."},
        [sh_rep],
        {"key": "fmt", "params": {"filename": "last title", "field": "format"}, "reason": "bad"},
    )[0] is None


def test_show_omits_python_repr_quotes_and_answer_sig_allows_bool_number_shape_reuse():
    assert sg._show("advanced-console") == "advanced-console"
    assert sg._show("${HOSTNAME}") == "${HOSTNAME}"
    assert sg._show("'quoted'") == "'quoted'"
    assert sg._show(None) == "None"
    assert sg._show(["a"]) == '["a"]'
    assert sg.answer_sig("false")["kind"] == "bool"
    assert sg.answer_sig("true")["kind"] == "bool"
    assert sg.sig_mismatch(sg.answer_sig("false"), "0", exact=False) is None
    assert sg.sig_mismatch(sg.answer_sig("1"), "true", exact=False) is None
    assert sg.sig_mismatch(sg.answer_sig("false"), "0", exact=True) is not None
    assert sg.sig_mismatch(sg.answer_sig("1024"), "unknown", exact=False) is not None


def test_clean_answer_strips_interior_zero_width_and_map_context_includes_controls(monkeypatch):
    assert sg.clean_answer("/api\u200b/v1\u200b/Books\u200b/{id}") == "/api/v1/Books/{id}"
    assert sg.fold("/api\u200b/v1\u200b/Books\u200b/{id}") == sg.fold("/api/v1/Books/{id}")

    monkeypatch.setattr(sg.lookup, "search_pages", lambda site, task, k=20: ([], []))
    m = {
        "site": "demo.test",
        "base_url": "https://demo.test/",
        "templates": [],
        "connectors": [],
        "site_actions": [],
        "pages": [
            {
                "url": "https://demo.test/app#/a",
                "title": "Route A",
                "h1": "Route A",
                "headings": ["Route A"],
                "controls": [{"sel": "button.route-a", "tag": "button", "role": "", "text": "A", "aria": "Route A"}],
            },
            {
                "url": "https://demo.test/app#/b",
                "title": "Route B",
                "h1": "Route B",
                "headings": ["Route B"],
                "controls": [
                    {"sel": f"button.b-{i}", "tag": "button", "role": "", "text": f"B{i}", "aria": f"Action {i}"}
                    for i in range(24)
                ],
            },
        ],
    }
    ctx_b = sg.map_context(m, "Click B23", "https://demo.test/app#/b")
    assert 'Start page headings: ["Route B"]' in ctx_b
    assert "Visible controls on start page:" in ctx_b
    assert "sel='button.route-a'" not in ctx_b
    assert "sel='button.b-0'" in ctx_b and "sel='button.b-23'" in ctx_b


def test_mutation_no_retry_records_shot_failure_reason(monkeypatch):
    bad = run_res(answer=None, error="RuntimeError: target control missing", final_text="menu", full_text="menu")
    install_writer_run(monkeypatch, [bad])
    monkeypatch.setattr(sg.store, "get", lambda site: None)
    task = {"task": "Add item", "site": "example.test", "start_url": "https://example.test/",
            "id": "mut-log", "task_kind": "mutate", "effect_class": "session_write",
            "allow_mutation_retry": False}
    out = sg.solve_script(task, "model", max_writes=3, reuse=False)
    assert out["verified"] is False
    assert any("target control missing" in e for e in out["errors"])
    assert any("allow_mutation_retry=False" in e for e in out["errors"])


def test_shape_reuse_short_scalar_and_cardinal_words_and_no_shape_clobber(monkeypatch, tmp_path):
    url_sig = sg.answer_sig('"https://github.com/shuding/nextra"')
    assert sg.sig_mismatch(url_sig, "true", exact=False) is None
    assert sg.sig_mismatch(url_sig, "true", exact=True) is not None
    assert sg.sig_mismatch(url_sig, "x" * 200, exact=False) is not None

    table_code = (
        "def run(page, params):\n"
        "    words = 'zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen'\n"
        "    return params['count']\n"
    )
    assert sg.slot_literals(table_code, {"count": "fourteen"}) == []
    prose_code = (
        "def run(page, params):\n"
        "    label = 'Eleven cases, twelve pending, thirteen reviewed'\n"
        "    return params['count']\n"
    )
    assert sg.slot_literals(prose_code, {"count": "eleven"}) == ["Eleven cases, twelve pending, thirteen reviewed"]
    hard_code = "def run(page, params):\n    target = 'fourteen'\n    return params['count']\n"
    assert sg.slot_literals(hard_code, {"count": "fourteen"}) == ["fourteen"]

    db = tmp_path / "atlas.db"
    real_save_shape, real_index_task = sg.store.save_shape, sg.store.index_task
    monkeypatch.setattr(sg.store, "DB", db)
    monkeypatch.setattr(sg, "OUT", tmp_path / "gen")
    monkeypatch.setattr(sg.drift, "entry_fingerprint", lambda code, start: None)
    writer_a = {
        "shape": "default of {prop}",
        "params": {"prop": "option0"},
        "code": "def run(page, params):\n    return params['prop']",
    }
    writer_b = {
        "shape": "default of {prop}",
        "params": {"prop": "option425"},
        "code": "def run(page, params):\n    val = params['prop']\n    return val",
    }
    writer_c = {
        "shape": "default of {prop}",
        "params": {"prop": "option495"},
        "code": "def run(page, params):\n    out = params['prop']\n    return out",
    }
    m = {"site": "example.test", "version": 1, "base_url": "https://example.test/", "templates": [],
         "connectors": [], "site_actions": [], "pages": []}
    c = sg.store.conn()
    c.execute("INSERT INTO active VALUES (?, 1, 'now', 'test')", ("example.test",))
    c.commit()
    install_writer_run(
        monkeypatch,
        [run_res(answer="option0", final_text="option0 option425 option495", full_text="option0 option425 option495"),
         run_res(answer="option425", final_text="option0 option425 option495", full_text="option0 option425 option495"),
         run_res(answer="option495", final_text="option0 option425 option495", full_text="option0 option425 option495")],
        writer_payloads=[writer_a, writer_b, writer_c],
    )
    monkeypatch.setattr(sg.store, "get", lambda site, version=None: m if site == "example.test" else None)
    monkeypatch.setattr(sg.store, "save_shape", real_save_shape)
    monkeypatch.setattr(sg.store, "index_task", real_index_task)
    task_a = {"task": "What is the default for option0?", "site": "example.test",
              "start_url": "https://example.test/props", "id": "a"}
    task_b = {"task": "What is the default for option425?", "site": "example.test",
              "start_url": "https://example.test/props", "id": "b"}
    task_c = {"task": "What is the default for option495?", "site": "example.test",
              "start_url": "https://example.test/props", "id": "c"}
    assert sg.solve_script(task_a, "model", reuse=False)["verified"] is True
    assert sg.solve_script(task_b, "model", reuse=False)["verified"] is True
    assert sg.solve_script(task_c, "model", reuse=False)["verified"] is True
    assert sg.store.indexed_task("example.test", task_a["task"]) is not None
    assert sg.store.indexed_task("example.test", task_b["task"]) is not None
    assert sg.store.indexed_task("example.test", task_c["task"]) is not None
    assert len(sg.store.shapes_for("example.test")) == 3


def test_shape_reuse_indexes_child_with_child_answer_signature(monkeypatch, tmp_path):
    db = tmp_path / "atlas_child_sig.db"
    real_save_shape, real_index_task = sg.store.save_shape, sg.store.index_task
    monkeypatch.setattr(sg.store, "DB", db)
    monkeypatch.setattr(sg, "OUT", tmp_path / "gen_child")
    monkeypatch.setattr(sg.drift, "entry_fingerprint", lambda code, start: None)
    monkeypatch.setenv("ATLAS_INTENT", "0")
    monkeypatch.setenv("ATLAS_HTTP", "0")
    m = {"site": "example.test", "version": 1, "base_url": "https://example.test/", "templates": [],
         "connectors": [], "site_actions": [], "pages": []}
    c = sg.store.conn()
    c.execute("INSERT INTO active VALUES (?, 1, 'now', 'test')", ("example.test",))
    c.commit()
    parent_url = '"https://github.com/shuding/nextra"'
    page_body = f'docsRepositoryBase {parent_url} darkMode true'
    writer = {
        "shape": "default for {prop}",
        "params": {"prop": "docsRepositoryBase"},
        "code": "def run(page, params):\n    return params['prop']",
    }
    install_writer_run(
        monkeypatch,
        [run_res(answer=parent_url, final_text=page_body, full_text=page_body),
         run_res(answer="true", final_text=page_body, full_text=page_body)],
        writer_payloads=[writer],
    )
    monkeypatch.setattr(sg.store, "get", lambda site, version=None: m if site == "example.test" else None)
    monkeypatch.setattr(sg.store, "save_shape", real_save_shape)
    monkeypatch.setattr(sg.store, "index_task", real_index_task)

    parent_task = {"task": "What default is shown for docsRepositoryBase?", "site": "example.test",
                   "start_url": "https://example.test/props", "id": "p"}
    child_task = {"task": "What default is shown for darkMode?", "site": "example.test",
                  "start_url": "https://example.test/props", "id": "c"}
    assert sg.solve_script(parent_task, "model", reuse=False)["verified"] is True
    child_out = sg.solve_script(child_task, "model", reuse=True)
    assert child_out["verified"] is True and child_out["reuse"] == "shape" and child_out["answer"] == "true"

    child_ix = sg.store.indexed_task("example.test", child_task["task"])
    assert child_ix is not None
    assert sg.sig_mismatch(child_ix["answer_sig"], "true", exact=True) is None
    assert sg.sig_mismatch(child_ix["answer_sig"], parent_url, exact=True) is not None


NO_CHANGE = {"complete": True, "effect_call": False, "input_dispatched": False, "offsite_navigation": False, "write_request": False,
             "storage_changed": False, "dom_changed": False, "url_changed": False}
MUT_TASK = {"task": "Add one pencil to the cart", "site": "example.test", "start_url": "https://example.test/",
            "id": "mut-probe", "task_kind": "mutate", "effect_class": "session_write", "allow_mutation_retry": False}


def test_mutating_step_that_changed_nothing_gets_one_repair(monkeypatch):
    failed = run_res(answer=None, error="TimeoutError: heading not found", final_text="nothing",
                     state_probe=NO_CHANGE, mutations=[{"kind": "cookie_change", "names": ["theme"]}])
    calls, runs = install_writer_run(monkeypatch, [failed, run_res()])
    out = sg.solve_script(MUT_TASK, "model", max_writes=3, reuse=False)
    assert len(runs) == len(calls["write"]) == 2
    assert out["verified"] is True
    assert any("failed before any observed state change" in e for e in out["errors"])


def test_mutating_step_never_gets_a_second_no_change_repair(monkeypatch):
    failed = run_res(answer=None, error="TimeoutError: heading not found", final_text="nothing",
                     state_probe=NO_CHANGE)
    calls, runs = install_writer_run(monkeypatch, [failed, failed, run_res()])
    out = sg.solve_script(MUT_TASK, "model", max_writes=3, reuse=False)
    assert len(runs) == 2
    assert out["verified"] is False
    assert "mutating step already executed in the browser; refusing retry" in out["errors"][-1]


@pytest.mark.parametrize("evidence", [
    {"state_probe": {**NO_CHANGE, "dom_changed": True}},
    {"state_probe": {**NO_CHANGE, "url_changed": True}},
    {"state_probe": NO_CHANGE, "mutations": [{"kind": "dom_change", "url": "https://example.test/"}]},
    {"state_probe": NO_CHANGE, "requests": [["POST", "https://example.test/cart", False, False]]},
    {"state_probe": {**NO_CHANGE, "complete": False}},
    {"state_probe": {"complete": True}},  # flags missing: unknown, never "unchanged"
    {"state_probe": {**NO_CHANGE, "input_dispatched": True}},
    {"state_probe": {**NO_CHANGE, "effect_call": True}},
    {"state_probe": {k: v for k, v in NO_CHANGE.items() if k != "effect_call"}},
    {"state_probe": {**NO_CHANGE, "offsite_navigation": True}},
    {"state_probe": {**NO_CHANGE, "write_request": True}},
    {"state_probe": {**NO_CHANGE, "storage_changed": True}},
    {"state_probe": {**NO_CHANGE, "dom_changed": None}},
    {"state_probe": NO_CHANGE, "mutations": [{"kind": "storage_change", "scope": "sessionStorage", "keys": ["qty"]}]},
    {"state_probe": NO_CHANGE, "error": "RuntimeError: SIGN_IN_REQUIRED"},
    {"state_probe": NO_CHANGE, "error": "COMMIT_BLOCKED: Atlas never confirms"},
    {},  # no probe at all: a crashed or legacy run may have acted
])
def test_mutating_step_with_state_change_evidence_is_never_rerun(monkeypatch, evidence):
    failed = run_res(**{"answer": None, "error": "RuntimeError: confirmation missing", "final_text": "nothing",
                        **evidence})
    calls, runs = install_writer_run(monkeypatch, [failed, run_res()])
    out = sg.solve_script(MUT_TASK, "model", max_writes=3, reuse=False)
    assert len(runs) == len(calls["write"]) == 1
    assert out["verified"] is False
    assert "refusing retry" in out["errors"][-1]


def test_mutating_verifier_rejection_without_change_gets_one_repair(monkeypatch):
    calls, runs = install_writer_run(
        monkeypatch, [run_res(state_probe=NO_CHANGE), run_res()],
        verifier_payloads=[{"verdict": "fail", "reason": "never clicked", "next": "click it"},
                           {"verdict": "pass", "answer_span": "ready", "reason": "grounded"}])
    out = sg.solve_script(MUT_TASK, "model", max_writes=3, reuse=False)
    assert len(runs) == 2
    assert out["verified"] is True


def test_observed_state_change_rules():
    assert sg.observed_state_change(None) is True
    assert sg.observed_state_change({}) is True
    assert sg.observed_state_change({"state_probe": NO_CHANGE}) is False
    assert sg.observed_state_change({"state_probe": NO_CHANGE,
                                     "requests": [["GET", "https://x/", True, False]]}) is False
    assert sg.observed_state_change({"state_probe": NO_CHANGE,
                                     "mutations": [{"kind": "cookie_change", "names": ["theme"]}]}) is False
    assert sg.observed_state_change({"state_probe": NO_CHANGE,
                                     "mutations": [{"kind": "storage_change", "keys": ["k"]}]}) is True
    assert sg.observed_state_change({"state_probe": {"complete": True}}) is True
    assert sg.observed_state_change({"state_probe": {**NO_CHANGE, "complete": "yes"}}) is True


def test_approved_external_commit_stays_single_shot_without_change(monkeypatch):
    failed = run_res(answer=None, error="TimeoutError: no button", final_text="nothing", state_probe=NO_CHANGE)
    calls, runs = install_writer_run(monkeypatch, [failed, run_res()])
    task = {**MUT_TASK, "id": "commit", "effect_class": "external_commit", "approved_commit": True}
    out = sg.solve_script(task, "model", max_writes=3, reuse=False)
    assert len(runs) == 1
    assert out["verified"] is False


def test_mutating_run_receives_the_harness_start_url(monkeypatch):
    calls, runs = install_writer_run(monkeypatch, [run_res()])
    sg.solve_script(MUT_TASK, "model", max_writes=3, reuse=False)
    assert runs[0]["params"]["__atlas_start_url"] == "https://example.test/"
    assert sg.observed_state_change({"state_probe": NO_CHANGE,
                                     "requests": [{"method": "PUT", "url": "https://x/"}]}) is True


@pytest.mark.parametrize("error", ["COMMIT_BLOCKED: blocked", "POLICY_BLOCKED: no", "TimeoutError: no button"])
def test_approved_commit_with_retry_opt_in_is_still_single_shot(monkeypatch, error):
    failed = run_res(answer=None, error=error, final_text="nothing", state_probe=NO_CHANGE)
    calls, runs = install_writer_run(monkeypatch, [failed, run_res()])
    task = {**MUT_TASK, "id": "commit-opt-in", "effect_class": "external_commit", "approved_commit": True,
            "allow_mutation_retry": True}
    out = sg.solve_script(task, "model", max_writes=3, reuse=False)
    assert len(runs) == 1
    assert out["verified"] is False


@pytest.mark.parametrize("error", ["COMMIT_BLOCKED: blocked", "POLICY_BLOCKED: no", "RuntimeError: SIGN_IN_REQUIRED"])
def test_terminal_signal_stops_a_mutating_step_even_with_retry_opt_in(monkeypatch, error):
    failed = run_res(answer=None, error=error, final_text="nothing", state_probe=NO_CHANGE)
    calls, runs = install_writer_run(monkeypatch, [failed, run_res()])
    task = {**MUT_TASK, "id": "terminal-opt-in", "allow_mutation_retry": True}
    out = sg.solve_script(task, "model", max_writes=3, reuse=False)
    assert len(runs) == 1
    assert "terminal signal" in out["errors"][-1]
