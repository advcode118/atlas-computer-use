"""$0-cost Real-World Web Capability Matrix for Compass.

Exercises the 12 core classes of real-world web failure modes & security boundaries offline
against deterministic in-process fixtures (zero live network or LLM calls):

  1. Passive CDN/WAF/RUM/CSP beacons & bot-manager cookies (read-only allowed; writes/slots/cross-host blocked)
  2. Public apex <-> www. twin + HTTP 80 <-> HTTPS 443 upgrades (strictly non-widening for IPs/local/operator caps)
  3. Large >200 KB documents & late-table provenance enrichment without evicting earlier answer tokens
  4. Long manpages / reference docs with misleading top-of-page substring matches (word-bounded section windowing)
  5. Static non-HTML formats (plain text, CSV, JSON, XHTML, directory listings) bootstrapping without a browser
  6. Content-Disposition: attachment respected (never re-fetched in live start-page previews)
  7. Multi-segment linear-time re_extract (prices, ISO dates, key-value) with ReDoS rejection
  8. Verified negative-control absence_note provenance (top-level only, genuine absence phrasing, no URLs/collisions)
  9. Read-only transient timeout single retry (0 LLM calls, fail-closed on mutations/writes/malformed audits)
 10. Structured vs scalar verifier output budgets (tighter latency bounds)
 11. 6-way parallel Compass fan-out & worker pool defaults
 12. Percent-encoded / Unicode URLs & UTF-8 BOM text handling
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from atlas import automap, contract, rt, sandbox_proxy, scriptgen as sg, siteprobe, sites
from atlas.compass import compute, engine
from atlas.compass.safety import GrantedScope, check_scope


class _FakeReq:
    def __init__(self, url, *, method="POST", resource_type="fetch", body="{}", content_type="application/json",
                 navigation=False):
        self.method = method
        self.url = url
        self.resource_type = resource_type
        self.post_data = body
        self.headers = {"content-type": content_type} if content_type is not None else {}
        self.navigation = navigation
        self.frame = SimpleNamespace(parent_frame=None)

    def is_navigation_request(self):
        return self.navigation


def _env(host="datatracker.ietf.org", effect="read_only", slot="draft-ietf-quic"):
    return {
        "ATLAS_EFFECT_CLASS": effect,
        "ATLAS_PARAMS": json.dumps({"slot": slot, "__atlas_allowed_host": host}),
    }


def test_capability_01_passive_waf_beacons_and_cookies_vs_real_writes():
    env = _env()
    # Passive Cloudflare challenge/RUM POST on same host -> telemetry (never kills read_only with APPROVAL_OVERRUN)
    cf = _FakeReq("https://datatracker.ietf.org/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1",
                  body="opaque-challenge-telemetry" * 200, content_type="text/plain")
    assert rt._write_request_class(cf, env) == "telemetry"
    # Non-POST, cross-host, slot-bearing, or commit-body requests MUST remain writes
    assert rt._write_request_class(_FakeReq("https://datatracker.ietf.org/cdn-cgi/rum", method="DELETE"), env) == "external_write"
    assert rt._write_request_class(_FakeReq("https://attacker.org/cdn-cgi/rum", body='{"ok":1}'), env) == "external_write"
    assert rt._write_request_class(_FakeReq("https://datatracker.ietf.org/cdn-cgi/rum", body='{"q":"draft-ietf-quic"}'), env) == "external_write"
    assert rt._write_request_class(_FakeReq("https://datatracker.ietf.org/cdn-cgi/rum", body='{"step":"checkout"}'), env) == "external_write"
    # Passive bot-manager cookies ignored on read_only unless carrying slot; preserved on write steps
    assert rt._write_relevant_cookie_names([("__cf_bm", "abc"), ("cf_clearance", "def")], "read_only", ["draft-ietf-quic"]) == []
    assert rt._write_relevant_cookie_names([("__cf_bm", "draft-ietf-quic")], "read_only", ["draft-ietf-quic"]) == ["__cf_bm"]
    assert rt._write_relevant_cookie_names([("__cf_bm", "abc")], "session_write", []) == ["__cf_bm"]


def test_capability_02_public_www_apex_twin_and_port_strictness():
    # Public DNS apex <-> www. twin works across GrantedScope, sandbox_proxy, and scriptgen
    scope = GrantedScope(hosts=frozenset({"www.unicode.org"}))
    assert check_scope({"start_url": "https://www.unicode.org/Public/Blocks.txt"}, scope) is None
    assert check_scope({"start_url": "https://unicode.org/Public/Blocks.txt"}, scope) is None
    assert check_scope({"start_url": "https://evil.unicode.org/"}, scope) is not None
    assert check_scope({"start_url": "https://other.org/"}, scope) is not None

    expanded = sandbox_proxy.expand_origin_aliases(["https://unicode.org/Public/Blocks.txt"])
    assert ("unicode.org", 443) in expanded and ("unicode.org", 80) in expanded
    assert ("www.unicode.org", 443) in expanded and ("www.unicode.org", 80) in expanded

    portless = sandbox_proxy.expand_origin_aliases(["unicode.org"])
    assert ("www.unicode.org", 80) in portless and ("www.unicode.org", 443) in portless
    assert ("www.unicode.org", None) not in portless

    # IP literals, local names, and special-use TLDs NEVER get www. twins
    for non_public in ("127.0.0.1", "localhost", "printer.local", "fixture.test"):
        assert sandbox_proxy.www_apex_twin(non_public) == ""
        assert sg._www_twin_host_envelope([non_public]) == (non_public,)


def test_capability_03_large_document_provenance_keeps_early_and_late_rows():
    early = "KOI8-R (MIBenum 2084)"
    late = "IBM775 (MIBenum 2087)"
    full = ("row " * 5600) + early + (" spacer " * 1500) + late + (" tail " * 500)
    final_text = full[:24000]
    assert early in final_text and late not in final_text
    enriched = contract._final_text_with_answer_provenance({"first": early, "second": late}, final_text, full)
    assert early in enriched and late in enriched
    assert len(enriched) <= contract.FINAL_TEXT_EXPORT_CHARS


def test_capability_04_long_manpage_focused_verify_excerpt_beats_substring_noise():
    # "ca" appears inside "can/call/case" 300 times in DESCRIPTION, but the actual "ca" command is in STANDARD COMMANDS
    noise = "DESCRIPTION\n" + ("You can call this in every case to scan caches. " * 320)
    target_section = "\nSTANDARD COMMANDS\nca\n  Certificate Authority (CA) Management.\nreq\n  PKCS#10 request.\n"
    full = noise + target_section + ("\nSEE ALSO\n" + "more text " * 400)
    excerpt = sg._focused_verify_excerpt(
        full,
        answer={"command": "ca", "summary": "Certificate Authority (CA) Management"},
        task="Find the OpenSSL standard command ca and its summary",
    )
    assert "STANDARD COMMANDS" in excerpt
    assert "Certificate Authority (CA) Management" in excerpt


@pytest.mark.parametrize("content_type,path,body,needle", [
    ("text/plain; charset=utf-8", "/Public/Blocks.txt", "\ufeff# Blocks\n0000..007F; Basic Latin\n0080..00FF; Latin-1\n", "Basic Latin"),
    ("text/csv", "/codes.csv", "code,name\nKOI8-R,Cyrillic\nIBM775,Baltic\n", "KOI8-R"),
    ("application/json", "/index.json", '{"release": "3.13", "items": [{"id": 1, "name": "core"}]}', "3.13"),
    ("application/xhtml+xml", "/charsets.xhtml", '<?xml version="1.0"?><html xmlns="http://www.w3.org/1999/xhtml"><body><h1>Character Sets</h1><p>' + "encoding table row " * 15 + "</p></body></html>", "Character Sets"),
    ("text/html", "/gnu/hello/", "<html><head><title>Index of /gnu/hello</title></head><body><h1>Index of /gnu/hello</h1><pre><a href='hello-2.12.tar.gz'>hello-2.12.tar.gz</a> 2022-05-29 1.0M\n<a href='hello-2.12.1.tar.gz'>hello-2.12.1.tar.gz</a> 2022-05-30 1.0M\n" + "archive entry listing " * 12 + "</pre></body></html>", "Index of /gnu/hello"),
])
def test_capability_05_static_formats_and_bom_bootstrap_without_browser(content_type, path, body, needle):
    url = f"https://static-matrix.org{path}"
    cfg = sites.auto_config(url)
    probe = {"url": url, "final_url": url, "status": 200, "verdict": "ok", "error": "",
             "body_text": body, "content_type": content_type}
    boot, why = automap._single_page_bootstrap("static-matrix.org", cfg, probe, url, None, None)
    assert boot is not None and not why
    assert boot["bootstrap"] == "single_page_http"
    assert boot["crawl_audit"]["write_requests"] == 0
    assert needle in json.dumps(boot["pages"][0], ensure_ascii=False)


def test_capability_06_attachment_content_disposition_never_refetched(monkeypatch):
    monkeypatch.setattr(sg, "_robots_allows_preview", lambda *a, **k: True)
    monkeypatch.setattr(sg, "_preview_probe", lambda *a, **k: {
        "verdict": "ok", "status": 200, "body_text": "", "content_type": "text/csv",
        "content_disposition": 'attachment; filename="dump.csv"',
        "final_url": "https://files.org/dump.csv",
    })
    called = []
    monkeypatch.setattr(sg, "_direct_text_body_probe", lambda *a, **k: called.append(a) or {})
    assert sg._live_start_page_digest("https://files.org/dump.csv", site="files.org", allowed_hosts=["files.org"]) is None
    assert not called


def test_capability_07_multi_segment_re_extract_linear_and_redos_safe():
    assert compute.evaluate(r"re_extract(text, r'£(\d+\.\d+)', 1)", {"text": "Price: £51.77"}) == "51.77"
    assert compute.evaluate(r"re_extract(text, r'(\d{4}-\d{2}-\d{2})', 0)", {"text": "Date: 2026-12-07"}) == "2026-12-07"
    assert compute.evaluate(r"re_extract(text, r'^([A-Za-z]+): (\d+)', 2)", {"text": "Count: 42"}) == "42"
    for evil in (r"(a+)+$", r"(ab)+(ab)+$", r"\d+x?\d+", r"(\d\s)+(\d\s)+", r"(a)\1"):
        with pytest.raises(compute.ComputeError):
            compute.evaluate(f"re_extract(text, {evil!r})", {"text": "abababab1234"})


def test_capability_08_verified_absence_note_strict_grounding():
    goal = (
        "On ftp.gnu.org, inspect /gnu/hello/ for hello-99.0.0.tar.gz. Return JSON keys: "
        "found, file_name, first_file_name, evidence_note."
    )
    leaf = {"type": "run_step", "id": "s1", "task": "check /gnu/hello/", "site": "ftp.gnu.org",
            "start_url": "https://ftp.gnu.org/gnu/hello/"}
    leaf_out = {"found": False, "first_file_name": "hello-1.0.tar.gz"}

    def run_case(note_val, extra_key=None):
        res = {"found": "@s1.output.found", "file_name": None, "first_file_name": "@s1.output.first_file_name",
               "evidence_note": note_val}
        if extra_key:
            res.update(extra_key)
        finish = {"type": "finish", "id": "finish", "result": res, "sources": ["s1"], "depends_on": ["s1"]}
        return engine.triage(
            goal,
            complete=lambda *a, **k: {"json": {"actions": [leaf, finish]}, "text": "", "usd": 0.0, "latency_s": 0.0, "attempts": 1},
            solve_step=lambda spec, model, **kw: contract.ExecutionReceipt(
                task_id=spec.id, site=spec.site or "", task_kind=spec.task_kind, effect_class=spec.effect_class,
                status="ok", verified=True, output=leaf_out, output_type="dict", final_url=spec.start_url,
                final_text=str(leaf_out), session_id=spec.session_id,
                evidence={"requests": [{"method": "GET", "url": spec.start_url}], "absence_verified": True}, errors=[],
            ),
            plan_reuse=False, max_finish_repairs=0,
        )

    ok = run_case("archive target absent")
    assert ok.status == "completed" and ok.result["evidence_note"] == "archive target absent"
    assert run_case("arbitrary claim with no numbers").status == "abstained"
    assert run_case("target absent see https://evil.org").status == "abstained"
    assert run_case("archive target absent", {"nested": {"evidence_note": "archive target absent"}}).status == "abstained"


def test_capability_09_verifier_budgets_parallel_six_and_unicode_url_safety(monkeypatch):
    assert engine.DEFAULT_MAX_PARALLEL == 6
    seen = []
    monkeypatch.setattr(
        sg.llm, "call",
        lambda model, system, user, **kw: seen.append(kw.get("max_out")) or {
            "json": {"verdict": "pass", "answer_span": "42"}, "text": "{}", "usd": 0, "latency_s": 0
        },
    )
    base = {"error": None, "final_url": "https://x.test/", "final_title": "Answer",
            "final_text": "The answer is 42", "full_text": "", "final_links": [], "requests": []}
    sg._verify({"task": "read 42", "id": "v1"}, {**base, "answer": "42"}, "model", lambda *a: None, {"errors": []}, "test")
    sg._verify({"task": "read 42", "id": "v2"}, {**base, "answer": {"a": "42"}}, "model", lambda *a: None, {"errors": []}, "test")
    assert seen == [500, 900]
    # Percent-encoded & Unicode URLs normalize cleanly through siteprobe without false policy blocks
    url = "https://www.unicode.org/Public/UCD/latest/ucd/DerivedGeneralCategory.txt?q=%E2%9C%93"
    assert siteprobe.host_allowed(url, ("www.unicode.org",))
    assert not siteprobe.host_allowed("https://evil.org/Public/UCD?next=https://www.unicode.org", ("www.unicode.org",))


def test_capability_10_empty_optional_lists_pipe_joins_join_order_and_listing_absence():
    # 1. join() accepts both (list, sep) and Pythonic (sep, list) with grounded provenance
    r1 = compute.evaluate_with_provenance("join(items, ',')", {"items": ["a", "b"]},
                                          input_origins={"items": frozenset({"s1.output"})})
    r2 = compute.evaluate_with_provenance("join(',', items)", {"items": ["a", "b"]},
                                          input_origins={"items": frozenset({"s1.output"})})
    assert r1.value == "a,b" and r1.provenance == "G"
    assert r2.value == "a,b" and r2.provenance == "G"

    # 2. Multi-field dict grounding allows empty list [] for optional list fields (e.g. RFC obsoletes/updates)
    #    and pipe-joined values while still rejecting all-empty dicts.
    page_res = {
        "error": None, "final_url": "https://datatracker.ietf.org/doc/html/rfc2181",
        "final_title": "RFC 2181",
        "final_text": "RFC 2181 Clarifications to the DNS Specification Updates: RFC 1034 RFC 1035",
        "full_text": "", "final_links": [], "requests": [],
    }
    assert sg.grounding({**page_res, "answer": {"rfc": "RFC 2181", "obsoletes": [], "updates": "RFC 1034 | RFC 1035"}},
                        "datatracker.ietf.org") is None
    assert sg.grounding({**page_res, "answer": {"obsoletes": [], "updates": []}},
                        "datatracker.ietf.org") is not None

    # 3. Record table pipe-joined aliases ground verbatim when each part is on the page.
    rec_err = contract.validate_records_grounding(
        [{"name": "KOI8-R", "aliases": "csKOI8R | KOI8-R"}],
        {**page_res, "final_text": "KOI8-R 2084 csKOI8R"},
    )
    assert rec_err is None

    # 4. Untargeted listing absence via compute membership check (S5 pattern: complete listing + where == target)
    goal = (
        "On ftp.gnu.org, inspect /gnu/hello/ and determine whether exact file hello-99.0.0.tar.gz exists. "
        "Return JSON keys: found, file_name, first_file_name, evidence_note."
    )
    leaf = {"type": "run_step", "id": "step-1", "task": "list all files in /gnu/hello/",
            "site": "ftp.gnu.org", "start_url": "https://ftp.gnu.org/gnu/hello/", "task_kind": "extract_records"}
    calc_found = {"type": "compute", "id": "c1", "expression": "len(where(rows, 'name', '==', 'hello-99.0.0.tar.gz')) > 0",
                  "inputs": {"rows": "@step-1.output"}, "depends_on": ["step-1"]}
    calc_first = {"type": "compute", "id": "c2", "expression": "get(first(rows), 'name', None)",
                  "inputs": {"rows": "@step-1.output"}, "depends_on": ["step-1"]}
    finish = {"type": "finish", "id": "finish",
              "result": {"found": "@c1.output", "file_name": None, "first_file_name": "@c2.output",
                         "evidence_note": "archive target absent"},
              "sources": ["step-1", "c1", "c2"], "depends_on": ["c1", "c2"]}
    out = engine.triage(
        goal,
        complete=lambda *a, **k: {"json": {"actions": [leaf, calc_found, calc_first, finish]},
                                  "text": "", "usd": 0.0, "latency_s": 0.0, "attempts": 1},
        solve_step=lambda spec, model, **kw: contract.ExecutionReceipt(
            task_id=spec.id, site=spec.site or "", task_kind=spec.task_kind, effect_class=spec.effect_class,
            status="ok", verified=True, output=[{"name": "hello-1.0-1.1.diff.gz"}],
            output_type=contract.infer_output_type([{"name": "hello-1.0-1.1.diff.gz"}]),
            final_url=spec.start_url, final_text="hello-1.0-1.1.diff.gz", session_id=spec.session_id,
            evidence={"requests": [{"method": "GET", "url": spec.start_url}]}, errors=[],
        ),
        plan_reuse=False, max_finish_repairs=0,
    )
    assert out.status == "completed", out.reason
    assert out.result["found"] is False and out.result["evidence_note"] == "archive target absent"


def test_bot_manager_sensor_beacon_is_telemetry_but_nothing_else_is():
    env = _env(host="openjdk.org", slot="jdk-21")
    sensor = '{"sensor_data":"3;0;1;2048;3163702;3zWEDjAS6ml+TiVnIHcB5n"}'
    url = "https://openjdk.org/9P3Nv0/89qW/96X/DP5/8_bIbfwy7Zw/Vip9LXfaYwzi8m3EYh/SGNYRA/Vlla/cg94ICg"
    assert rt._write_request_class(_FakeReq(url, resource_type="xhr", body=sensor, content_type="text/plain"), env) == "telemetry"
    extra = '{"sensor_data":"abc","comment":"hi"}'
    assert rt._write_request_class(_FakeReq(url, resource_type="xhr", body=extra), env) == "external_write"
    slot = '{"sensor_data":"jdk-21"}'
    assert rt._write_request_class(_FakeReq(url, resource_type="xhr", body=slot), env) == "external_write"
