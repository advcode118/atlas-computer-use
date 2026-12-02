"""Offline coverage for browser external blocks, trusted empty reads, verified absence,
verifier errors, immediate compilation, and honest map context."""
import json
import tempfile
from pathlib import Path

import pytest

from atlas import contract, rt
from atlas import scriptgen as sg


def payload(obj):
    return {"json": obj, "text": json.dumps(obj), "usd": 0.0, "latency_s": 0.0}


def run_res(answer="ready", **kw):
    res = {"answer": answer, "error": None, "final_url": "https://example.test/search?q=zzz",
           "final_text": "Search results\nNo results found", "full_text": "Search results\nNo results found",
           "final_results_text": "No results found", "final_title": "Search", "final_links": [],
           "requests": [], "console_errors": [], "evidence": [], "downloads": [], "run_s": 0.01}
    res.update(kw)
    return res


def install_writer_run(monkeypatch, results, verifier_payloads=None):
    calls = {"write": [], "verify": []}

    def fake_llm(model, system, user, **kw):
        if system == sg.WRITER:
            calls["write"].append(user)
            return payload({"shape": "search", "params": {},
                            "code": "def run(page, params):\n    return []"})
        if system == sg.VERIFIER:
            calls["verify"].append(user)
            default = {"verdict": "pass", "answer_span": "", "reason": "grounded",
                       "absence": {"verified": True, "query": "zzz",
                                   "evidence_span": "No results found", "scope": "results_region"}}
            idx = len(calls["verify"]) - 1
            return payload(verifier_payloads[idx] if verifier_payloads else default)
        raise AssertionError(system)

    def fake_run_script(path, **kw):
        return results[min(len(calls["write"]) - 1, len(results) - 1)]

    monkeypatch.setattr(sg, "OUT", Path(tempfile.mkdtemp()))
    monkeypatch.setattr(sg.llm, "call", fake_llm)
    monkeypatch.setattr(sg, "run_script", fake_run_script)
    monkeypatch.setattr(sg.store, "get", lambda site: {"site": site, "base_url": "https://example.test/",
                                                       "version": 1, "templates": [], "pages": [], "links": [],
                                                       "connectors": [], "site_actions": []})
    monkeypatch.setattr(sg, "map_context", lambda *a, **k: "map context")
    monkeypatch.setattr(sg.store, "save_shape", lambda *a, **k: "shape-key")
    monkeypatch.setattr(sg.store, "index_task", lambda *a, **k: True)
    monkeypatch.setattr(sg.siteprobe, "probe", lambda url: {"verdict": "ok"})
    monkeypatch.setattr(sg, "maybe_compile", lambda *a, **k: None)
    return calls


def test_read_results_list_distinguishes_empty_results_from_missing_container(monkeypatch):
    seen = []

    def fake_ev(page, js, arg):
        seen.append(arg)
        return page.value

    class Page:
        value = []

    monkeypatch.setattr(rt, "ev", fake_ev)
    page = Page()
    assert rt.read_results_list(page, ".item", [], results_selector="#results") == []
    assert seen[0][2] == "#results"
    page.value = None
    with pytest.raises(RuntimeError, match="SELECTOR_MISSING: results container #results"):
        rt.read_results_list(page, ".item", [], results_selector="#results")


def test_external_block_detection_is_browser_status_or_canonical_challenge_only():
    rows = [{"url": "https://example.test/blocked", "status": 403}]
    block = rt.external_block_from_documents(rows)
    assert block["status"] == 403 and block["source"] == "browser_main_frame"
    assert rt.external_block_from_documents([{"url": "https://example.test/x", "status": 503}])["kind"] == "server_error"
    challenge = rt.external_block_from_documents(
        [{"url": "https://example.test/cf", "status": 200}], title="Just a moment...", text="cf-challenge running")
    assert challenge["kind"] == "bot_challenge"
    article = rt.external_block_from_documents(
        [{"url": "https://example.test/article", "status": 200}], title="Cloudflare captcha article",
        text="This article merely mentions captcha and Cloudflare.")
    assert article is None


def test_browser_external_block_stops_before_verifier_or_repairs(monkeypatch):
    blocked = run_res(answer=None, external_block={"source": "browser_main_frame", "kind": "http_status",
                                                  "status": 429, "url": "https://example.test/search",
                                                  "reason": "browser main-frame navigation received HTTP 429"})
    calls = install_writer_run(monkeypatch, [blocked])
    task = {"task": "Search for zzz", "site": "example.test", "start_url": "https://example.test/", "id": "blocked"}
    out = sg.solve_script(task, "model", reuse=True)
    assert out["external"] == "browser main-frame navigation received HTTP 429"
    assert out["external_block"]["status"] == 429
    assert len(calls["write"]) == 1 and calls["verify"] == []
    receipt = contract.receipt_from_solve(contract.StepSpec.from_task(task), out)
    assert receipt.status == "external"
    assert receipt.evidence["external_block"]["status"] == 429
    assert receipt.evidence["external_status"] == 429


def absence_spec(task="Does zzz exist?", kind="extract_records"):
    schema = {"type": "array", "fields": ["name"]} if kind == "extract_records" else {"fields": ["found"], "types": {"found": "boolean"}}
    return contract.StepSpec.from_task({"task": task, "site": "example.test", "start_url": "https://example.test/",
                                        "id": "absence", "task_kind": kind, "output_schema": schema})


def absence_vj(query="zzz", span="No results found", scope="results_region"):
    return {"verdict": "pass", "absence": {"verified": True, "query": query,
                                           "evidence_span": span, "scope": scope}}


def test_machine_checked_verified_absence_accepts_exact_region_evidence():
    spec = absence_spec()
    res = run_res(answer=[])
    why, details = sg.validate_verified_absence(
        {"task": "Does zzz exist?"}, res, absence_vj(), "example.test", spec)
    assert why is None
    assert details["scope"] == "results_region"
    assert sg.enforce_verified_absence({"task": "Does zzz exist?"}, res, absence_vj(), "example.test", spec) is None
    assert res["verified_absence"]["query"] == "zzz"


@pytest.mark.parametrize("mutate,needle", [
    (lambda r, v: r.update(error="SELECTOR_MISSING: .item"), "script errors"),
    (lambda r, v: r.update(requests_truncated=True), "request audit"),
    (lambda r, v: v["absence"].update(query="other"), "does not match"),
    (lambda r, v: v["absence"].update(evidence_span="0 results"), "verbatim"),
    (lambda r, v: r.update(final_url="https://evil.test/search"), "host"),
    (lambda r, v: r.update(final_text="", full_text="", final_results_text=""), "blank page"),
])
def test_machine_checked_verified_absence_fail_closed(mutate, needle):
    spec = absence_spec()
    res = run_res(answer=[])
    vj = absence_vj()
    mutate(res, vj)
    why, details = sg.validate_verified_absence({"task": "Does zzz exist?"}, res, vj, "example.test", spec)
    assert details is None and why and needle in why


def test_false_found_boolean_requires_structured_absence_gate(monkeypatch):
    spec = absence_spec(kind="extract_value")
    res = run_res(answer={"found": False})
    assert sg.grounding(res, "example.test", spec) is None  # rejection is deferred, not waived
    missing = {"verdict": "pass", "answer_fields": {"found": "No results found"}}
    assert "verified structured absence" in sg.enforce_verified_absence(
        {"task": "Does zzz exist?"}, res, missing, "example.test", spec)
    assert sg.enforce_verified_absence({"task": "Does zzz exist?"}, res, absence_vj(), "example.test", spec) is None


def test_empty_records_acceptance_and_receipt_absence_evidence(monkeypatch):
    install_writer_run(monkeypatch, [run_res(answer=[])])
    task = {"task": "Find records for zzz", "site": "example.test", "start_url": "https://example.test/",
            "id": "empty", "task_kind": "extract_records", "output_schema": {"type": "array", "fields": ["name"]}}
    out = sg.solve_script(task, "model", reuse=True)
    assert out["verified"] is True and out["answer"] == []
    receipt = contract.receipt_from_solve(contract.StepSpec.from_task(task), out)
    assert receipt.evidence["absence_verified"] is True
    assert receipt.evidence["absence_scope"] == "results_region"
    assert receipt.evidence["absence_quote"] == "No results found"
    assert receipt.evidence["absence_target"] == "zzz"
    assert receipt.evidence["absence_url"] == out["last_run"]["final_url"]


def test_unreadable_verifier_returns_explicit_error(monkeypatch):
    monkeypatch.setattr(sg.llm, "call", lambda *a, **k: {"json": None, "text": "not json", "usd": 0, "latency_s": 0})
    out = {"errors": []}
    vj = sg._verify({"task": "x", "id": "v"}, run_res(), "model", lambda *a: None, out, "test")
    assert vj == {"verdict": "error", "reason": "unreadable verifier verdict"}
    assert out["verdicts"][-1]["verdict"] == "error"


def test_first_acceptance_invokes_maybe_compile_with_locked_binding(monkeypatch):
    install_writer_run(monkeypatch, [run_res(answer=[])])
    compiles = []
    monkeypatch.setattr(sg, "maybe_compile", lambda *a, **k: compiles.append((a, k)))
    task = {"task": "Find records for zzz", "site": "example.test", "start_url": "https://example.test/",
            "id": "compile", "task_kind": "extract_records", "output_schema": {"type": "array", "fields": ["name"]}}
    assert sg.solve_script(task, "model", reuse=True)["verified"] is True
    assert len(compiles) == 1
    args, kw = compiles[0]
    assert args[0] == "example.test" and args[1] == task["task"]
    assert kw["binding"]["shape_key"] == "shape-key"
    assert kw["code_sha"] and kw["contract_key"] == contract.output_contract_key(contract.StepSpec.from_task(task))


def test_map_context_serializes_patterns_examples_forms_kv_and_honest_confidence(monkeypatch):
    monkeypatch.setattr(sg.lookup, "search", lambda *a, **k: ([], {}))
    monkeypatch.setattr(sg.lookup, "search_pages", lambda *a, **k: ([], {}))
    template = {"id": "search_results", "name": "search results", "purpose": "search results", "patterns": [r"/search", r"/query"], "regexes": [r"^/search"],
                "examples": ["https://example.test/search?q=one", "https://example.test/search?q=two"],
                "verified_on": 2, "held_out": 0,
                "kv": [{"name": "facts", "selector": "#facts", "example_keys": ["Author", "ISBN"]}],
                "fields": [], "lists": [],
                "forms": [{"id": "search", "selector": "#search", "method": "GET", "action": "/search",
                           "result_url_template": "/search?q={query}", "submit": "#go",
                           "fields": {"query": {"selector": "#q", "type": "text", "name": "q"},
                                      "lang": {"selector": "#lang", "type": "hidden", "name": "lang", "value": "en"}}}]}
    m = {"site": "example.test", "base_url": "https://example.test/", "templates": [template],
         "connectors": [], "site_actions": [], "pages": [], "links": []}
    text = sg.map_context(m, "find zzz", "https://example.test/")
    assert "/search" in text and "/query" in text
    assert "https://example.test/search?q=one" in text
    assert "result_url_template='/search?q={query}'" in text
    assert "hidden constant inputs" in text and "lang='en'" in text
    assert "keys ['Author', 'ISBN']" in text
    assert "held_out=0, so no unseen-page verification" in text
    assert "verified on unseen pages" not in text


def test_sign_in_required_beats_401_external_block_in_solver_and_receipt(monkeypatch):
    login_401 = run_res(
        answer=None,
        error="RuntimeError: SIGN_IN_REQUIRED",
        final_url="https://example.test/login?next=/dashboard",
        external_block={"source": "browser_main_frame", "kind": "http_status",
                        "status": 401, "url": "https://example.test/login?next=/dashboard",
                        "reason": "browser main-frame navigation received HTTP 401"},
    )
    calls = install_writer_run(monkeypatch, [login_401])
    task = {"task": "Read dashboard plan", "site": "example.test",
            "start_url": "https://example.test/dashboard", "id": "signin401"}
    out = sg.solve_script(task, "model", reuse=True)
    assert out.get("needs_sign_in") is True
    assert not out.get("external")
    assert len(calls["write"]) == 1 and calls["verify"] == []
    receipt = contract.receipt_from_solve(contract.StepSpec.from_task(task), out)
    assert receipt.status == "needs_sign_in"
