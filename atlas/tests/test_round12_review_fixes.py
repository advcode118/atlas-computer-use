from atlas import compiled, contract, rt, store
from atlas import scriptgen as sg
from atlas.contract import receipt_from_solve

from test_contract_requests import SITE, TwoAttemptWorld

TASK = {"id": "t", "site": SITE, "start_url": f"https://{SITE}/", "task": "What is the total on the service page?"}
GET = {"requests": [["GET", f"https://{SITE}/total", True, False]]}


def test_write_observed_precision_stops_second_dispatch_and_read_recall_still_repairs(monkeypatch, tmp_path):
    post = {"answer": None, "error": "grounding failed",
            "requests": [["POST", f"https://{SITE}/write", False, False]]}
    world = TwoAttemptWorld(monkeypatch, tmp_path, [post, GET])
    out = sg.solve_script(TASK, "fake")
    receipt = receipt_from_solve(TASK, out)
    assert world.executed == 1 and not out["verified"]
    assert receipt.evidence["write_observed"] is True
    assert {"kind": "http_write", "method": "POST", "url": f"https://{SITE}/write"} in receipt.side_effects

    clean_first = {"answer": None, "error": "grounding failed", "requests": [["GET", f"https://{SITE}/x", True, False]]}
    world = TwoAttemptWorld(monkeypatch, tmp_path, [clean_first, GET])
    out = sg.solve_script(TASK, "fake")
    assert world.executed == 2 and out["verified"], out.get("errors")


def test_url_slot_path_construction_beats_coincidental_query_value():
    code = 'def run(page, params):\n    url = f"https://shop.test/branch/{params[\'branch\']}"\n    goto(page, url)'
    got = sg.infer_url_slot_map(code, {"branch": "20"}, "https://shop.test/branch/20?page_size=20")
    assert got == {"branch": {"query": [], "path": [2], "fragment": []}}

    hit = {"slots": {"branch": "20"}, "fixed": {},
           "answer_sig": {"_final_url": "https://shop.test/branch/20?page_size=20", "_url_slot_map": got}}
    res = {"answer": "Opened", "final_url": "https://shop.test/branch/50?page_size=50",
           "final_title": "", "final_primary_heading": "", "full_text": "details\nOpened",
           "final_text": "details\nOpened"}
    assert sg.shape_target_refusal("open branch 50", res, hit, {"branch": "50"}) is None
    wrong = dict(res, final_url="https://shop.test/branch/20?page_size=50")
    assert sg.shape_target_refusal("open branch 50", wrong, hit, {"branch": "50"})


def test_url_slot_ambiguous_donor_component_records_no_mapping():
    code = 'def run(page, params):\n    goto(page, base + params["branch"])'
    assert sg.infer_url_slot_map(code, {"branch": "20"}, "https://shop.test/branch/20?page_size=20") == {}


def test_closed_dialog_details_and_template_are_not_compiled_replay_identity():
    html = """<html><head><title>Plain</title></head><body>
    <dialog><h1>Alice</h1></dialog><details><h1>Bob</h1></details><template><h1>Carol</h1></template>
    <p>visible answer</p></body></html>"""
    root = compiled.parse(html)
    assert compiled.primary_heading(root) == ""
    assert compiled.text_of(root).strip() == "visible answer"
    open_html = '<details open><h1>Alice</h1></details><p>visible answer</p>'
    assert compiled.primary_heading(compiled.parse(open_html)) == "Alice"


def test_results_heading_is_not_identity_but_answer_row_is_and_receipt_carries_path():
    hit = {"slots": {"name": "Brian"}, "fixed": {}, "answer_sig": {"_final_url": "https://people.test/results"}}
    res = {"answer": "1980", "final_url": "https://people.test/results", "final_title": "",
           "final_primary_heading": "Results for Alice",
           "final_text": "Results for Alice\nBrian born 1980", "full_text": "Results for Alice\nBrian born 1980"}
    assert sg.shape_target_refusal("When was Alice born?", res, hit, {"name": "Alice"})

    row = dict(res, final_text="Brian born 1980\nAlice born 1981", full_text="Brian born 1980\nAlice born 1981",
               final_row_texts=["Alice born 1981"], answer="1981")
    assert sg.shape_target_refusal("When was Alice born?", row, hit, {"name": "Alice"}) is None
    assert row["identity_evidence"]["path"] == "row"
    out = {"answer": "1981", "verified": True, "ok_run": True, "last_run": row, "errors": []}
    receipt = receipt_from_solve({"task": "When was Alice born?", "site": "people.test"}, out)
    assert receipt.evidence["identity_bound"] is True
    assert receipt.evidence["target_token"] == "Alice" and receipt.evidence["evidence_path"] == "row"


def test_compact_object_schema_rejects_scalar_and_stacked_label_uses_own_value():
    schema = {"fields": ["name"], "strict_fields": True}
    assert contract.validate_output_keys("Alice", schema).startswith("output contract mismatch")
    assert contract.validate_output_keys({"name": "Alice"}, schema) is None

    page = "Name\nAlice\nSeller\nBob"
    assert sg._replacement_bound_to_field("Bob", "name", page) is False
    assert sg._replacement_bound_to_field("Alice", "name", page) is True


def test_exact_json_scalar_survives_solve_step_end_to_end(monkeypatch, tmp_path):
    exact = "Exact Title  "
    run = {"answer": exact, "final_text": "Exact Title", "full_text": "Exact Title",
           "network_json": [{"url": f"https://{SITE}/api/item", "json": {"title": exact}}],
           "requests": [["GET", f"https://{SITE}/total", True, False]]}
    world = TwoAttemptWorld(monkeypatch, tmp_path, [run])
    original_call = world.call

    def trimmed_verifier(model, system, user, **kw):
        if system is sg.VERIFIER:
            payload = {"verdict": "pass", "answer_span": "Exact Title", "reason": "visible", "next": ""}
            return {"json": payload, "text": "", "usd": 0.0, "latency_s": 0.0}
        return original_call(model, system, user, **kw)

    monkeypatch.setattr(sg.llm, "call", trimmed_verifier)
    spec = contract.StepSpec(task="What is the exact title?", site=SITE, start_url=f"https://{SITE}/", id="json")
    receipt = sg.solve_step(spec, "fake")
    assert receipt.status == "ok", receipt.errors
    assert receipt.output == exact
    assert any(e.get("label") == "json_exact_match" and e.get("value") == exact
               for e in receipt.evidence.get("evidence", []))


def test_indexed_exact_binding_preserves_verified_url_slot_map(monkeypatch, tmp_path):
    monkeypatch.setattr(store, "DB", tmp_path / "store.db")
    script = tmp_path / "shape.py"
    script.write_text("def run(page, params):\n    return page_title(page)\n", encoding="utf-8")
    mapping = {"page": {"query": ["page"], "path": [], "fragment": []}}
    shape_sig = {"kind": "str", "_final_url": "https://shop.test/items?page=2", "_url_slot_map": mapping}
    key = store.save_shape("shop.test", "open page {page}", "items", {"page": "2"}, str(script), shape_sig,
                           "Open page 2", live_verified=True)
    assert key
    assert store.index_task("shop.test", "Open page 3", key, {"page": "3"}, {"kind": "str"})
    hit = store.indexed_task("shop.test", "Open page 3")
    assert hit["task_answer_sig"] == {"kind": "str"}  # the raw per-task signature stays publication-safe
    assert hit["answer_sig"]["_url_slot_map"] == mapping  # merged metadata is execution-view only
    assert sg._recorded_url_slot_map(hit, "page")["query"] == ["page"]


def test_max_external_operations_reaches_runtime_params_and_receipt_fails_closed(monkeypatch):
    captured = {}

    def fake_run_script(path, timeout=90, key=None, params=None, **kw):
        captured.update(params or {})
        return {"answer": None, "requests": []}

    monkeypatch.setattr(sg, "run_script", fake_run_script)
    sg.execute("x.py", key="shop.test", params={"sku": "1"}, max_external_operations=1)
    assert captured["__max_external_operations"] == 1
    assert captured["__atlas_allowed_host"] == "shop.test"

    spec = {"task": "update the cart", "site": "shop.test", "max_external_operations": 1}
    out = {"answer": None, "errors": [], "verified": False, "ok_run": False,
           "last_run": {"approval_overrun": True, "final_url": "https://shop.test/cart",
                        "requests": [["POST", "https://shop.test/cart", False, False]]}}
    receipt = receipt_from_solve(spec, out)
    assert receipt.status == "failed" and receipt.verified is False
    assert receipt.evidence["approval_overrun"] is True
    assert any("approval overrun" in e for e in receipt.errors)


def test_empty_records_are_verified_absence_only_with_schema_and_zero_result_evidence(monkeypatch, tmp_path):
    run = {"answer": [], "final_text": "No matching records", "full_text": "No matching records",
           "final_results_text": "No matching records",
           "requests": [["GET", f"https://{SITE}/total", True, False]]}
    world = TwoAttemptWorld(monkeypatch, tmp_path, [run])
    original_call = world.call

    def absence_verifier(model, system, user, **kw):
        if system is sg.VERIFIER:
            payload = {"verdict": "pass", "answer_span": "", "reason": "zero results confirmed", "next": "",
                       "absence": {"verified": True, "query": "matching records",
                                   "evidence_span": "No matching records", "scope": "results_region"}}
            return {"json": payload, "text": "", "usd": 0.0, "latency_s": 0.0}
        return original_call(model, system, user, **kw)

    monkeypatch.setattr(sg.llm, "call", absence_verifier)
    schema = {"type": "array", "items": {"type": "object", "properties": {"name": {"type": "string"}}}}
    spec = contract.StepSpec(task="List matching records", site=SITE, start_url=f"https://{SITE}/", id="empty",
                             task_kind="extract_records", output_schema=schema)
    receipt = sg.solve_step(spec, "fake")
    assert receipt.status == "ok" and receipt.output == [], receipt.errors
    assert receipt.evidence.get("absence_verified") is True

    # Without structured verifier absence evidence, empty records fail closed.
    TwoAttemptWorld(monkeypatch, tmp_path, [run])
    unverified = sg.solve_step(spec, "fake")
    assert unverified.status == "abstained" and unverified.output is None

    no_evidence = dict(run, final_text="Results", full_text="Results", final_results_text="Results")
    why = sg.grounding(no_evidence, SITE, spec)
    assert why == "empty answer"
    schema_min = {**schema, "min_items": 1}
    assert sg.grounding(dict(run), SITE, contract.StepSpec(task="List matching records", site=SITE,
                                                           task_kind="extract_records", output_schema=schema_min)) == "empty answer"


def test_kv_js_reads_table_and_definition_list_key_value_structures():
    from playwright.sync_api import sync_playwright

    html = """
    <table id="kv">
      <tr><th>Header key</th><td>header value</td></tr>
      <tr><td>Plain key</td><td>plain value</td></tr>
      <tr><td>wide</td><td>ignored</td><td>third</td></tr>
    </table>
    <dl id="defs">
      <dt>Direct key</dt><dd>direct value</dd>
      <div><dt>Div key</dt><dd>div value</dd></div>
      <li><dt>List key</dt><dd>list value</dd></li>
      <section><dt>Section key</dt><dd>section value</dd></section>
    </dl>
    """
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.set_content(html)
            assert rt.read_kv(page, "#kv") == {"Header key": "header value", "Plain key": "plain value"}
            assert rt.read_kv(page, "#defs") == {"Direct key": "direct value", "Div key": "div value",
                                                 "List key": "list value", "Section key": "section value"}
        finally:
            browser.close()
