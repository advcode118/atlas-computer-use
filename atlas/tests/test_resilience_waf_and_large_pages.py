"""Passive CDN/WAF request handling and large-page provenance regressions."""
from __future__ import annotations

import http.server
import json
import threading
import time
from types import SimpleNamespace

import pytest

from atlas import contract, rt
from atlas.contract import receipt_from_solve


class Req:
    def __init__(self, url, resource_type="fetch", body="{}", navigation=False, method="POST",
                 content_type="application/json"):
        self.method = method
        self.url = url
        self.resource_type = resource_type
        self.post_data = body
        self.headers = {"content-type": content_type} if content_type is not None else {}
        self.navigation = navigation
        self.frame = SimpleNamespace(parent_frame=None)

    def is_navigation_request(self):
        return self.navigation


def write_env(effect="read_only", slots=None):
    params = {"slot": "needle-123", "__atlas_allowed_host": "example.test"}
    params.update(slots or {})
    return {"ATLAS_EFFECT_CLASS": effect, "ATLAS_PARAMS": json.dumps(params)}


@pytest.mark.parametrize("path,resource_type", [
    ("/cdn-cgi/challenge-platform/h/g/turnstile", "fetch"),
    ("/cdn-cgi/rum", "beacon"),
    ("/cdn-cgi/bm/cv/12345", "xhr"),
    ("/cdn-cgi/trace", "other"),
    ("/_sec/cp_challenge/abc", "xhr"),
    ("/akam/13/pixel", "beacon"),
    ("/_vercel/insights/view", "fetch"),
    ("/_vercel/speed-insights/vitals", "fetch"),
    ("/csp-report", "other"),
    ("/report-uri", "other"),
])
def test_passive_cdn_waf_beacons_are_telemetry_on_read_only(path, resource_type):
    body = "x" * 8192  # Cloudflare challenge telemetry is commonly several KB, larger than analytics events.
    req = Req("https://example.test" + path, resource_type=resource_type, body=body, content_type="text/plain")
    assert rt._write_request_class(req, write_env()) == "telemetry"


def test_passive_infra_beacon_rejects_non_post_cross_host_and_malformed_json():
    env = write_env()
    # DELETE/PUT/PATCH must never be excused as passive beacons even on /cdn-cgi/*
    for method in ("DELETE", "PUT", "PATCH"):
        req = Req("https://example.test/cdn-cgi/rum", method=method, body='{"ok":1}')
        assert rt._write_request_class(req, env) == "external_write"
    # Cross-host /cdn-cgi/* POST must fail closed
    cross = Req("https://other.test/cdn-cgi/challenge-platform/h/g/x", body='{"ok":1}')
    assert rt._write_request_class(cross, env) == "external_write"
    # Malformed JSON claiming application/json or commit vocabulary in payload must fail closed
    bad_json = Req("https://example.test/cdn-cgi/rum", body="not-json", content_type="application/json")
    assert rt._write_request_class(bad_json, env) == "external_write"
    commit_body = Req("https://example.test/cdn-cgi/rum", body='{"action":"checkout"}', content_type="application/json")
    assert rt._write_request_class(commit_body, env) == "external_write"
    # Multipart form uploads, form-encoded data, forbidden JSON keys, and missing allowed_host must fail closed
    upload = Req("https://example.test/cdn-cgi/rum", body="--boundary", content_type="multipart/form-data")
    assert rt._write_request_class(upload, env) == "external_write"
    form_enc = Req("https://example.test/cdn-cgi/rum", body="a=1&b=2", content_type="application/x-www-form-urlencoded",
                   resource_type="beacon")
    assert rt._write_request_class(form_enc, env) == "external_write"
    secret_json = Req("https://example.test/cdn-cgi/rum", body='{"password":"p"}', content_type="application/json",
                      resource_type="beacon")
    assert rt._write_request_class(secret_json, env) == "external_write"
    no_host_env = {"ATLAS_EFFECT_CLASS": "read_only", "ATLAS_PARAMS": "{}"}
    assert rt._write_request_class(
        Req("https://example.test/cdn-cgi/rum", body='{"ok":1}', resource_type="beacon"), no_host_env
    ) == "external_write"
    # Forbidden key past element 50 in a JSON array and oversized node trees must fail closed
    tail_secret = json.dumps([{"k": i} for i in range(60)] + [{"password": "p"}])
    assert rt._write_request_class(
        Req("https://example.test/cdn-cgi/rum", body=tail_secret, content_type="application/json"), env
    ) == "external_write"
    huge_array = json.dumps([1] * 2500)
    assert rt._write_request_class(
        Req("https://example.test/cdn-cgi/rum", body=huge_array, content_type="application/json"), env
    ) == "external_write"


@pytest.mark.parametrize("url,expected", [
    ("https://example.test/checkout", "external_commit"),
    ("https://example.test/order", "external_commit"),
    ("https://example.test/api/submit", "external_write"),
    ("https://example.test/cart/add", "external_write"),
    ("https://example.test/login", "external_write"),
    ("https://example.test/cdn-cgi/challenge-platform/api/submit", "external_write"),
    ("https://example.test/cdn-cgi/not-a-known-beacon", "external_write"),
])
def test_real_mutation_routes_stay_writes_even_near_beacon_paths(url, expected):
    assert rt._write_request_class(Req(url), write_env()) == expected


def test_infra_beacon_never_carries_task_slot_values():
    env = write_env()
    body_hit = Req("https://example.test/cdn-cgi/challenge-platform/h/g/x", body='{"v":"needle-123"}')
    url_hit = Req("https://example.test/cdn-cgi/challenge-platform/needle-123")
    assert rt._write_request_class(body_hit, env) == "external_write"
    assert rt._write_request_class(url_hit, env) == "external_write"


def test_infra_beacon_payload_bound_and_transport_are_fail_closed():
    url = "https://example.test/cdn-cgi/challenge-platform/h/g/x"
    assert rt._write_request_class(Req(url, body="x" * 65536, content_type="text/plain"), write_env()) == "telemetry"
    assert rt._write_request_class(Req(url, body="x" * 65537, content_type="text/plain"), write_env()) == "external_write"
    navigation = Req(url, resource_type="document", navigation=True)
    assert rt._write_request_class(navigation, write_env()) == "external_write"
    assert rt._write_request_class(Req(url, resource_type="script"), write_env()) == "external_write"


def test_passive_waf_cookie_carrying_slot_or_on_write_step_is_preserved():
    kept, slot_hits = rt._write_relevant_cookie_audit([("__cf_bm", "token-needle-123")], "read_only", ["needle-123"])
    assert kept == ["__cf_bm"] and slot_hits == ["__cf_bm"]
    assert rt._write_relevant_cookie_names([("__cf_bm", "opaque")], "session_write", ["needle-123"]) == ["__cf_bm"]
    # Slot-bearing passive cookie survives contract filtering even on read_only steps
    slot_effects = contract.observed_side_effects(
        {"mutations": [{"kind": "cookie_change", "names": ["__cf_bm"], "carries_slot": True, "slot_names": ["__cf_bm"]}]},
        read_only=True,
    )
    assert slot_effects == [{"kind": "cookie_change", "names": ["__cf_bm"], "carries_slot": True, "slot_names": ["__cf_bm"]}]
    write_effects = contract.observed_side_effects(
        {"mutations": [{"kind": "cookie_change", "names": ["__cf_bm"]}]},
        read_only=False,
    )
    assert write_effects == [{"kind": "cookie_change", "names": ["__cf_bm"]}]


def test_page_excerpt_enrichment_never_evicts_earlier_answer_even_with_many_late_values():
    early = "ALPHA_EARLY_MARKER_111"
    # Place early inside the original 20,000-char head (offset ~16,000) so trimming head threatens eviction.
    prefix = ("pad " * 4000) + early + (" filler " * 700)
    assert 15000 < prefix.index(early) < 19000
    late_values = [f"LATE_VALUE_{i:03d}_TOKEN" for i in range(60)]
    tail = "".join(f"{' spacer ' * 45}{val}{' tail ' * 45}" for val in late_values)
    full_text = prefix + tail
    final_text = full_text[:20000]
    assert early in final_text
    assert all(val not in final_text for val in late_values)
    answer = {"early": early, **{f"k{i}": val for i, val in enumerate(late_values)}}
    enriched = contract._final_text_with_answer_provenance(answer, final_text, full_text)
    assert early in enriched
    assert any(val in enriched for val in late_values)
    assert len(enriched) <= contract.FINAL_TEXT_EXPORT_CHARS


@pytest.mark.parametrize("written_date", ["9 Mar 2003", "09 Mar 2003", "9 March 2003"])
def test_page_export_finds_reformatted_iso_date_deep_in_plain_text_changelog(written_date):
    line = f"Changes in 1.2.0 ({written_date})"
    before = "ordinary changelog filler line without answer tokens\n" * 2500
    after = "more changelog filler\n" * 1600
    final_text = before + line + "\n- fixed a defect\n" + after
    assert len(final_text) > 150000
    assert final_text.index(line) > contract.FINAL_TEXT_EXPORT_CHARS

    enriched = contract._final_text_with_answer_provenance({"date_1_2_0": "2003-03-09"}, final_text, "")

    assert line in enriched
    assert len(enriched) <= contract.FINAL_TEXT_EXPORT_CHARS


def test_page_export_uses_compound_answer_version_fragments_for_changelog_rows():
    line = "Changes in 1.2.0 (9 Mar 2003)"
    before = "ordinary changelog filler line without answer tokens\n" * 2500
    final_text = before + line + "\n- fixed a defect\n" + ("more changelog filler\n" * 1600)

    enriched = contract._final_text_with_answer_provenance({"longest_interval": "1.2.0_to_1.2.5"}, final_text, "")

    assert line in enriched
    assert len(enriched) <= contract.FINAL_TEXT_EXPORT_CHARS


@pytest.mark.parametrize("literal,equivalent", [
    ("2003-03-09", "9 Mar 2003"),
    ("1.2.0_to_1.2.5", "1.2.0"),
])
def test_page_export_antieviction_requires_the_exact_initially_visible_literal(literal, equivalent):
    budget = 1000
    head = ("x" * 965 + literal).ljust(budget, "y")
    missing_line = f"MISSING_TOKEN {equivalent}"
    final_text = head + "\n" + missing_line + "\n" + ("z" * 200)
    answer = {"kept": literal, "late": "MISSING_TOKEN"}

    enriched = contract._final_text_with_answer_provenance(answer, final_text, "", budget=budget)

    assert missing_line in enriched
    assert literal in enriched
    assert len(enriched) <= budget


def test_page_export_missing_provenance_search_is_bounded_for_five_thousand_scalars():
    rows = [{"value": f"Absent Value {i:04d} Token"} for i in range(5000)]
    final_text = ("ordinary table filler with no matching tokens\n" * 3200)[:160000]

    started = time.perf_counter()
    enriched = contract._final_text_with_answer_provenance(rows, final_text, "")
    elapsed = time.perf_counter() - started

    assert enriched == final_text[:contract.FINAL_TEXT_EXPORT_CHARS]
    assert elapsed < 0.5


def test_page_export_non_ascii_absent_scalar_classification_is_bounded():
    rows = [{"value": f"AbsentéValue{i:04d}"} for i in range(2000)]
    final_text = ("ordinary table filler with no matching tokens\n" * 1400)[:67000]

    started = time.perf_counter()
    enriched = contract._final_text_with_answer_provenance(rows, final_text, "")
    elapsed = time.perf_counter() - started

    assert len(final_text) > contract.FINAL_TEXT_EXPORT_CHARS
    assert enriched == final_text[:contract.FINAL_TEXT_EXPORT_CHARS]
    assert elapsed < 0.15


def test_page_export_missing_provenance_search_stratifies_head_middle_and_tail():
    rows = [{"value": f"MISSING_VALUE_{i:03d}"} for i in range(200)]
    head = "plain filler line\n" * 3000
    middle_row = "row MISSING_VALUE_100 middle"
    tail_row = "row MISSING_VALUE_199 tail"
    final_text = head + middle_row + "\n" + ("middle filler\n" * 40) + tail_row + "\n"
    assert len(final_text) > contract.FINAL_TEXT_EXPORT_CHARS

    enriched = contract._final_text_with_answer_provenance(rows, final_text, "")

    assert middle_row in enriched
    assert tail_row in enriched
    assert len(enriched) <= contract.FINAL_TEXT_EXPORT_CHARS


@pytest.mark.parametrize("name", ["__cf_bm", "cf_clearance", "_cfuvid", "_abck", "bm_sz", "ak_bmsc", "aws-waf-token"])
def test_passive_waf_cookies_do_not_count_as_write_side_effects(name):
    assert rt._write_relevant_cookie_names([name], "read_only") == []
    assert contract.observed_side_effects({"mutations": [{"kind": "cookie_change", "names": [name]}]}) == []


def test_real_cookies_survive_passive_waf_cookie_filtering():
    effects = contract.observed_side_effects({
        "mutations": [{"kind": "cookie_change", "names": ["__cf_bm", "cart_id", "session_user"]}],
    })
    assert effects == [{"kind": "cookie_change", "names": ["cart_id", "session_user"]}]
    assert rt._write_relevant_cookie_names(["__cf_bm", "cart_id"], "read_only") == ["cart_id"]


class CookieHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        body = b"<html><head><title>cookies</title></head><body><main>cookie page</main></body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        for name, value in self.server.cookies:
            self.send_header("Set-Cookie", f"{name}={value}; Path=/")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def test_browser_cookie_audit_filters_waf_noise_but_keeps_real_cookies(monkeypatch):
    pw = pytest.importorskip("playwright.sync_api")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), CookieHandler)
    server.cookies = [("__cf_bm", "cloudflare"), ("cf_clearance", "clearance"), ("cart_id", "cart-1")]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setenv("ATLAS_EFFECT_CLASS", "read_only")
    monkeypatch.setenv("ATLAS_PARAMS", json.dumps({
        "__atlas_allowed_host": base.split("//", 1)[1],
        "__max_external_operations": 0,
    }))
    try:
        def run(page):
            page.goto(base + "/", wait_until="domcontentloaded")
            return page.title()

        with pw.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                out = rt.run_in_browser(browser, run)
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert out["error"] is None and out["answer"] == "cookies"
    assert out.get("mutations") == [{"kind": "cookie_change", "names": ["cart_id"]}]
    assert contract.observed_side_effects(out) == [{"kind": "cookie_change", "names": ["cart_id"]}]


class BatchPage:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def evaluate(self, script, arg=None):
        self.calls.append((script, arg))
        return self.result


def test_large_document_batch_capture_uses_one_evaluate_and_raw_length_trigger():
    answer = [{"code": f"REC-{i:03d}"} for i in range(1, 61)]
    page = BatchPage({"snippets": [{"text": "REC-054    Derived General Category 54"}]})
    data = {"text_length": 350000, "all_text_length": 350000}
    body = "x" * 199999  # whitespace normalization can leave the captured slice below 200,000 chars

    text = rt._batched_answer_around_text(page, answer, "short visible head", data, body)

    assert text == "REC-054    Derived General Category 54"
    assert len(page.calls) == 1
    script, needles = page.calls[0]
    assert script == rt.ANSWER_AROUND_BATCH_JS
    assert "REC-054" in needles and len(needles) == 60


def test_large_document_batch_capture_has_zero_ipc_on_small_pages_or_visible_answers():
    page = BatchPage({"snippets": [{"text": "unexpected"}]})
    assert rt._batched_answer_around_text(page, "REC-054", "head", {"text_length": 1000}, "x" * 1000) == ""
    assert page.calls == []

    large = {"text_length": 250000}
    assert rt._batched_answer_around_text(page, "REC-054", "head REC-054", large, "x" * 200000) == ""
    assert page.calls == []


def test_answer_batch_needles_are_unique_and_capped_at_600():
    answer = [{"code": f"REC-{i:03d}"} for i in range(1, 640)]
    answer.append({"code": "REC-001"})  # exact duplicates do not consume another slot
    needles = rt._answer_batch_values(answer, "visible head")
    assert len(needles) == 600
    assert needles[0] == "REC-001" and needles[-1] == "REC-600"


class LargeDocumentHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        body = self.server.document.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def large_document_server():
    padding = "\n".join(f"padding row {i:04d} " + "x" * 90 for i in range(2100))
    records = "\n".join(f"REC-{i:03d}\tDerived General Category {i}" for i in range(1, 61))
    assert len(padding) > 205000
    document = "<html><body><main><pre>" + padding + "\n" + records + "</pre></main></body></html>"
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), LargeDocumentHandler)
    server.document = document
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield SimpleNamespace(url=f"http://127.0.0.1:{server.server_port}", document=document)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_browser_batch_grounding_finds_record_54_past_byte_200000(monkeypatch, large_document_server):
    pw = pytest.importorskip("playwright.sync_api")
    host = large_document_server.url.split("//", 1)[1]
    monkeypatch.setenv("ATLAS_EFFECT_CLASS", "read_only")
    monkeypatch.setenv("ATLAS_PARAMS", json.dumps({
        "__atlas_allowed_host": host,
        "__max_external_operations": 0,
    }))
    answer = [{"code": "REC-054", "category": "Derived General Category 54"}]

    def run(page):
        page.goto(large_document_server.url + "/", wait_until="domcontentloaded")
        return answer

    with pw.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            out = rt.run_in_browser(browser, run)
        finally:
            browser.close()

    assert out["error"] is None
    assert out["answer"] == answer
    assert "REC-054" not in out["final_text"]
    assert "REC-054" in out.get("full_text", "")
    assert "Derived General Category 54" in out.get("full_text", "")
    assert "\n...\n" not in out.get("full_text", "")  # overlapping row hits are merged into one verbatim snippet
    page_text = (out.get("final_text") or "") + "\n" + (out.get("full_text") or "")
    why = contract.validate_records_grounding(
        answer, page_text, schema={"fields": ["code", "category"]}, page_url=out.get("final_url"))
    assert why is None


def solve_out(answer, final_text, full_text=""):
    return {
        "answer": answer,
        "verified": True,
        "ok_run": True,
        "shots": 1,
        "errors": [],
        "last_run": {
            "final_url": "https://iana.test/assignments/character-sets",
            "final_text": final_text,
            "full_text": full_text,
            "requests": [],
        },
    }


def test_receipt_page_excerpt_includes_matched_rows_past_the_head_slice():
    row = "KOI8-R  KOI8-U  IBM775  character-set aliases"
    final_text = ("p" * 100000) + "\n" + row + "\n" + ("t" * 50000)
    assert len(final_text) >= 150000
    answer = [{"charset": "KOI8-R"}, {"charset": "KOI8-U"}, {"charset": "IBM775"}]

    receipt = receipt_from_solve({"task": "Extract rows", "site": "iana.test"}, solve_out(answer, final_text))

    excerpt = receipt.page_excerpt
    assert receipt.status == "ok"
    assert excerpt is not None and len(excerpt) <= contract.FINAL_TEXT_EXPORT_CHARS
    assert row in excerpt
    for value in ("KOI8-R", "KOI8-U", "IBM775"):
        assert value in excerpt
    assert "\n...\n" in excerpt
    assert receipt.evidence["page_excerpt"] == excerpt


def test_receipt_page_excerpt_is_byte_identical_when_answers_already_in_head():
    final_text = "KOI8-R KOI8-U IBM775\n" + ("p" * 30000)
    answer = [{"charset": "KOI8-R"}, {"charset": "KOI8-U"}, {"charset": "IBM775"}]

    receipt = receipt_from_solve({"task": "Extract rows", "site": "iana.test"}, solve_out(answer, final_text))

    assert receipt.final_text == final_text[:contract.FINAL_TEXT_EXPORT_CHARS]
    assert receipt.page_excerpt == receipt.final_text
    assert "page_excerpt" not in receipt.evidence
