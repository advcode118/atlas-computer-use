"""Offline regression tests for scriptgen W4 speed, grounding, compilation and warm-replay fixes."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from atlas import scriptgen as sg  # noqa: E402
from atlas import siteprobe, store  # noqa: E402
from atlas.contract import StepSpec  # noqa: E402


def _digest():
    return {
        "title": "Downloads",
        "headings": ["Downloads", "Stable releases"],
        "links": [
            {"text": "Home", "href": "https://example.test/"},
            {"text": "SQLite download", "href": "https://example.test/download"},
        ],
        "tables": [{"headers": ["Package", "Version"], "sample_rows": [["alpha", "1.0"], ["beta", "2.0"]]}],
        "text_preview": "\n".join(["intro filler"] * 80 + ["SQLite download count is 4"] + ["tail"] * 80),
    }


def _map(start="https://example.test/", digest=None):
    page = {"url": start, "headings": ["Downloads"], "controls": [], "forms": []}
    if digest is not None:
        page["digest"] = digest
    return {"site": "example.test", "base_url": start, "version": 1, "templates": [], "pages": [page],
            "links": [], "connectors": [], "site_actions": [], "probes": []}


def test_start_page_digest_block_is_bounded_and_task_focused():
    block = sg._start_page_structure_block(_digest(), "How many SQLite downloads are shown?")
    assert "Start-page live structure:" in block
    assert '"Stable releases"' in block
    assert '"[0] Package", "[1] Version"' in block
    assert "SQLite download -> https://example.test/download" in block
    assert "SQLite download count is 4" in block
    assert len(block.split("focused text preview", 1)[-1]) < 2400


def test_map_context_uses_stored_start_page_digest_without_live_fetch(monkeypatch):
    monkeypatch.setattr(sg.lookup, "search", lambda *a, **k: ([], None))
    monkeypatch.setattr(sg.lookup, "search_pages", lambda *a, **k: ([], None))

    def forbidden(*a, **k):
        raise AssertionError("stored digests must not trigger a live fetch")

    monkeypatch.setattr(sg, "_live_start_page_digest", forbidden)
    ctx = sg.map_context(_map(digest=_digest()), "How many SQLite downloads?", "https://example.test/")
    assert "Start-page live structure:" in ctx
    assert "SQLite download count is 4" in ctx


def test_map_context_falls_back_to_live_preview_when_start_digest_is_missing(monkeypatch):
    monkeypatch.setattr(sg.lookup, "search", lambda *a, **k: ([], None))
    monkeypatch.setattr(sg.lookup, "search_pages", lambda *a, **k: ([], None))
    monkeypatch.setattr(sg, "_live_start_page_digest", lambda *a, **k: _digest())
    ctx = sg.map_context(_map(), "SQLite downloads", "https://example.test/")
    assert "Start-page live structure:" in ctx


def test_live_start_page_preview_parses_read_only_html_and_respects_offline(monkeypatch):
    html = """<html><head><title>Index</title></head><body>
    <h1>Package index</h1><a href="/alpha">Alpha package</a>
    <table><tr><th>Name</th><th>Version</th></tr><tr><td>alpha</td><td>1.0</td></tr></table>
    <p>Alpha downloads are available.</p><script>ignored()</script></body></html>"""
    calls = []

    def probe(url, timeout=10.0, include_body=False, allowed_hosts=None):
        calls.append(url)
        if url.endswith("/robots.txt"):
            return {"status": 404, "verdict": "ok", "body_text": ""}
        return {"status": 200, "verdict": "ok", "body_text": html, "content_type": "text/html",
                "final_url": url}

    monkeypatch.setattr(siteprobe, "probe", probe)
    digest = sg._live_start_page_digest("https://example.test/", site="example.test")
    assert digest["title"] == "Index"
    assert digest["headings"] == ["Package index"]
    assert digest["links"][0] == {"text": "Alpha package", "href": "https://example.test/alpha"}
    assert digest["tables"][0]["headers"] == ["Name", "Version"]
    assert "Alpha downloads are available" in digest["text_preview"]

    monkeypatch.setenv("ATLAS_OFFLINE", "1")
    calls.clear()
    assert sg._live_start_page_digest("https://example.test/", site="example.test") is None
    assert calls == []


def test_live_start_page_preview_honors_robots_disallow(monkeypatch):
    def probe(url, timeout=10.0, include_body=False, allowed_hosts=None):
        if url.endswith("/robots.txt"):
            return {"status": 200, "verdict": "ok", "body_text": "User-agent: *\nDisallow: /"}
        return {"status": 200, "verdict": "ok", "body_text": "<html>secret</html>"}

    monkeypatch.setattr(siteprobe, "probe", probe)
    assert sg._live_start_page_digest("https://example.test/private", site="example.test") is None


def test_writer_prompt_requires_digits_for_counts():
    assert 'numeric digit/integer (e.g. "4", not only a' in sg.WRITER
    assert "grounded to the counted items" in sg.WRITER


def test_verify_uses_low_effort_1200_tokens_and_lean_located_input(monkeypatch):
    calls = []
    limits = []

    def fake_call(model, system, user, **kw):
        calls.append(kw)
        return {"json": {"verdict": "pass", "answer_span": "needle"}, "text": "{}", "usd": 0, "latency_s": 0}

    def observe(res, limit=12000):
        limits.append(("observe", limit))
        return "obs"

    def task_window(res, task, limit):
        limits.append(("task", limit))
        return "taskwin"

    monkeypatch.setattr(sg.llm, "call", fake_call)
    monkeypatch.setattr(sg, "observe_text", observe)
    monkeypatch.setattr(sg, "task_window", task_window)
    final_text = "x" * 5000
    full_text = final_text + " context needle context"
    res = {"answer": "needle", "final_text": final_text, "full_text": full_text, "final_url": "https://x.test/",
           "final_links": [], "requests": []}
    vj = sg._verify({"task": "find needle", "id": "v"}, res, "m", lambda r, what: None, {"errors": []}, "test")
    assert vj["verdict"] == "pass"
    assert calls[0]["effort"] == "low"
    assert calls[0]["max_out"] == 500
    assert ("observe", 1800) in limits


def test_verify_keeps_wide_input_when_answer_is_not_located(monkeypatch):
    limits = []
    monkeypatch.setattr(sg.llm, "call", lambda *a, **k: {"json": {"verdict": "pass"}, "text": "{}", "usd": 0,
                                                              "latency_s": 0})
    monkeypatch.setattr(sg, "observe_text", lambda res, limit=12000: limits.append(("observe", limit)) or "obs")
    monkeypatch.setattr(sg, "task_window", lambda res, task, limit: limits.append(("task", limit)) or "taskwin")
    res = {"answer": "missing", "final_text": "x" * 5000, "full_text": "x" * 5000,
           "final_url": "https://x.test/", "final_links": [], "requests": []}
    sg._verify({"task": "find missing", "id": "v"}, res, "m", lambda r, what: None, {"errors": []}, "test")
    assert ("observe", 12000) in limits and ("task", 12000) in limits


def test_match_uses_low_effort_by_default(monkeypatch):
    calls = []
    monkeypatch.setattr(sg.llm, "call", lambda *a, **k: calls.append(k) or {"json": {}, "usd": 0, "latency_s": 0})
    sg._match({"task": "anything", "id": "m"}, [], "model", lambda r, what: None)
    assert calls[0]["effort"] == "low"


def test_writer_effort_low_on_shot_one_then_medium_on_repair(monkeypatch, tmp_path):
    calls = []

    def fake_llm(model, system, user, **kw):
        if system == sg.WRITER:
            calls.append(("write", kw.get("effort")))
            return {"json": {"shape": "read answer", "params": {},
                             "code": "def run(page, params):\n    return '42'\n"},
                    "text": "{}", "usd": 0, "latency_s": 0}
        verdict = "fail" if sum(1 for kind, _ in calls if kind == "verify") == 0 else "pass"
        calls.append(("verify", kw.get("effort")))
        return {"json": {"verdict": verdict, "answer_span": "42", "reason": "try again"},
                "text": "{}", "usd": 0, "latency_s": 0}

    def fake_execute(path, **kw):
        assert kw.get("effect_class") == "read_only"
        return {"answer": "42", "error": None, "final_url": "https://example.test/", "final_text": "answer 42",
                "full_text": "answer 42", "final_links": [], "requests": [], "evidence": [], "downloads": [],
                "run_s": 0.01}

    monkeypatch.setattr(sg, "OUT", tmp_path)
    monkeypatch.setattr(sg.llm, "call", fake_llm)
    monkeypatch.setattr(sg, "execute", fake_execute)
    monkeypatch.setattr(sg, "map_context", lambda *a, **k: "Start-page live structure:\n  title: x")
    monkeypatch.setattr(sg.store, "get", lambda site, version=None: _map())
    task = {"task": "How many entries are shown?", "site": "example.test", "start_url": "https://example.test/",
            "id": "count"}
    out = sg.solve_script(task, "model", max_writes=2, reuse=False)
    write_efforts = [effort for kind, effort in calls if kind == "write"]
    assert out["verified"] is True
    assert write_efforts[:2] == ["low", "medium"]


def test_writer_effort_environment_override_is_honored(monkeypatch, tmp_path):
    calls = []

    def fake_llm(model, system, user, **kw):
        calls.append((system, kw))
        if system == sg.WRITER:
            return {"json": {"shape": "read answer", "params": {}, "code": "def run(page, params):\n    return '42'\n"},
                    "text": "{}", "usd": 0, "latency_s": 0}
        return {"json": {"verdict": "pass", "answer_span": "42"}, "text": "{}", "usd": 0, "latency_s": 0}

    monkeypatch.setenv("ATLAS_WRITE_EFFORT", "high")
    monkeypatch.setattr(sg, "OUT", tmp_path)
    monkeypatch.setattr(sg.llm, "call", fake_llm)
    monkeypatch.setattr(sg, "execute", lambda path, **kw: {"answer": "42", "error": None,
        "final_url": "https://example.test/", "final_text": "42", "full_text": "42", "final_links": [],
        "requests": [], "evidence": [], "downloads": [], "run_s": 0.01})
    monkeypatch.setattr(sg, "map_context", lambda *a, **k: "Start-page live structure:\n  title: x")
    monkeypatch.setattr(sg.store, "get", lambda site, version=None: _map())
    out = sg.solve_script({"task": "How many entries?", "site": "example.test", "start_url": "https://example.test/",
                           "id": "count"}, "model", max_writes=1, reuse=False)
    assert out["verified"] is True
    assert [kw["effort"] for system, kw in calls if system == sg.WRITER] == ["high"]


def test_field_label_present_requires_explicit_label_structure():
    assert not sg._field_label_present("service_name", "Service Name and Transport Protocol Port Number Registry")
    assert sg._field_label_present("service_name", "service_name: tcp")
    assert sg._field_label_present("service_name", "Service Name")
    assert sg._field_label_present("service_name", "Service Name\tTransport Protocol")


def test_replacement_bound_to_field_by_answer_context_column():
    res = {"final_answer_contexts": {"answer": "tcp", "contexts": [{"column": "Service Name", "row": "", "sections": []}]}}
    assert sg._replacement_bound_to_field("tcp", "service_name", "unstructured page", res=res)


def test_replacement_bound_to_field_by_tsv_column():
    page = "Name\tService Name\tPort\nalpha\ttcp\t80\nbeta\tudp\t53"
    assert sg._replacement_bound_to_field("tcp", "service_name", page)
    assert not sg._replacement_bound_to_field("tcp", "name", page)


def test_apply_quote_noop_field_agreement_is_not_rejected():
    res = {"answer": {"service_name": "TCP"}, "final_url": "https://x.test/", "final_text": "unrelated",
           "full_text": "unrelated", "final_links": [], "requests": []}
    assert sg.apply_quote(res, {"answer_fields": {"service_name": "tcp"}}) is None


def test_apply_quote_rejects_replacement_bound_to_the_wrong_field():
    page = "service_name: tcp\nport: udp"
    res = {"answer": {"service_name": "tcp"}, "final_url": "https://x.test/", "final_text": page,
           "full_text": page, "final_links": [], "requests": []}
    why = sg.apply_quote(res, {"answer_fields": {"service_name": "udp"}})
    assert why and "not grounded to that field" in why


def test_answer_contexts_preserve_matching_fields_after_one_field_is_replaced():
    cap = {"answer": {"service": "tcp", "port": "80"},
           "fields": [
               {"field": "service", "value": "tcp", "contexts": [{"row": "alpha tcp 80", "column": "service", "sections": []}]},
               {"field": "port", "value": "80", "contexts": [{"row": "alpha tcp 80", "column": "port", "sections": []}]},
           ]}
    res = {"answer": {"service": "udp", "port": "80"}, "final_answer_contexts": cap}
    contexts = sg._answer_contexts(res)
    assert [c["field"] for c in contexts] == ["port"]


def test_answer_contexts_reject_capture_when_answer_keys_change():
    cap = {"answer": {"service": "tcp"},
           "fields": [{"field": "service", "value": "tcp", "contexts": [{"row": "tcp", "column": "", "sections": []}]}]}
    res = {"answer": {"service": "tcp", "port": "80"}, "final_answer_contexts": cap}
    assert sg._answer_contexts(res) == []


def test_compile_write_observed_ignores_passive_cookie_and_storage_changes():
    res = {"requests": [["GET", "https://example.test/"]],
           "mutations": [{"kind": "cookie_change", "names": ["a"]}, {"kind": "storage_change", "keys": ["k"]}]}
    assert not sg._compile_write_observed(res)
    assert sg._compile_write_observed({**res, "mutations": [{"kind": "dom_change", "url": "https://example.test/"}]})
    assert sg._compile_write_observed({"requests": [["POST", "https://example.test/write"]], "mutations": []})


def test_compile_hosts_include_bare_and_www_alias_for_same_site_final_url():
    hosts = sg._compile_hosts_for_run("sqlite.org", "https://www.sqlite.org/docs.html")
    assert "sqlite.org" in hosts and "www.sqlite.org" in hosts


def test_registered_mark_is_normalized_for_heading_reflection():
    res = {"final_title": "SQLite Documentation", "final_primary_heading": "SQLite Documentation"}
    assert sg._target_text_reflected("SQLite™", sg._main_target_text(res))
    assert sg._target_identity_path("SQLite™", {**res, "final_url": "https://sqlite.org/"}) == "heading"


def test_context_section_ignores_leading_section_numbers():
    ctx = {"row": "", "column": "", "sections": ["13.3.2 Unicode Versions"]}
    assert sg._context_slot_path("Unicode Versions", ctx, "answer") == "section"


def test_url_slug_positions_allow_glued_multitoken_segments():
    found = sg._url_slug_positions("Unicode 16.0.0", "https://unicode.org/versions/Unicode16.0.0/")
    assert ("path", 1) in found
    assert "exact" in found[("path", 1)][1]


def test_exhaustive_index_absence_needs_no_query_echo_or_zero_results_cue():
    task = {"task": "List every Zebra entry in the package index", "start_url": "https://example.test/index"}
    spec = StepSpec.from_task({**task, "task_kind": "extract_records", "output_schema": {"type": "array", "items": {"type": "object"}}})
    text = "Package index\nAlpha\nBeta\nGamma"
    res = {"answer": [], "error": None, "final_url": "https://example.test/index", "final_text": text,
           "full_text": text, "final_links": [], "requests": []}
    vj = {"absence": {"verified": True, "scope": "exhaustive_index", "query": "Zebra", "evidence_span": "Alpha\nBeta"}}
    why, details = sg.validate_verified_absence(task, res, vj, "example.test", spec)
    assert why is None and details["scope"] == "exhaustive_index"
    bad_text = text + "\nZebra"
    bad_res = {**res, "final_text": bad_text, "full_text": bad_text}
    why, _ = sg.validate_verified_absence(task, bad_res, vj, "example.test", spec)
    assert why and "still occurs" in why
    missing_span = {"absence": dict(vj["absence"], evidence_span="not on the page")}
    why, _ = sg.validate_verified_absence(task, res, missing_span, "example.test", spec)
    assert why and "not verbatim" in why


def test_verified_exhaustive_absence_replay_helper_is_deterministic():
    spec = StepSpec.from_task({"task": "list", "task_kind": "extract_records",
                               "output_schema": {"type": "array", "items": {"type": "object"}}})
    absence = {"scope": "exhaustive_index", "query": "Zebra", "evidence_span": "Alpha\nBeta", "url": "https://example.test/index"}
    hit = {"answer_sig": {"_final_url": "https://example.test/index", "verified_absence": absence}}
    text = "Package index\nAlpha\nBeta\nGamma"
    res = {"answer": [], "final_url": "https://example.test/index", "final_text": text, "full_text": text}
    assert sg._verified_exhaustive_absence_replay(res, hit, spec) == absence
    bad = "Package index\nAlpha\nBeta\nZebra"
    assert sg._verified_exhaustive_absence_replay({**res, "final_text": bad, "full_text": bad}, hit, spec) is None
    assert sg._verified_exhaustive_absence_replay({**res, "final_url": "https://example.test/other"}, hit, spec) is None


def test_zero_call_exact_warm_replay_of_verified_exhaustive_absence(monkeypatch, tmp_path):
    monkeypatch.setattr(store, "DB", tmp_path / "t.db")
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setattr(store, "SCRIPT_CACHE", tmp_path / "cache")
    monkeypatch.setenv("ATLAS_HTTP", "0")
    site = "example.test"
    task_text = "List every Zebra entry in the package index"
    con = store.conn()
    con.execute("INSERT INTO active VALUES (?, 1, 'now', 'test')", (site,))
    con.commit()
    con.close()
    monkeypatch.setattr(store, "get", lambda s, version=None: {"site": s, "base_url": "https://example.test/index", "version": 1,
                                                               "templates": [], "pages": [], "links": [], "connectors": [],
                                                               "site_actions": []})
    script = tmp_path / "absence.py"
    script.write_text("def run(page, params):\n    return []\n", encoding="utf-8")
    absence = {"scope": "exhaustive_index", "query": "Zebra", "evidence_span": "Alpha\nBeta",
               "url": "https://example.test/index"}
    sig = {"_final_url": "https://example.test/index", "_start_url": "https://example.test/index",
           "_url_slot_map": {}, "fix": {}, "records": True, "verified_absence": absence}
    key = store.save_shape(site, "list every {query} entry", "index", {"query": "Zebra"}, str(script), sig, task_text)
    store.index_task(site, task_text, key, {"query": "Zebra"}, sig,
                       contract_key=sg.contract.output_contract_key(sg.contract.StepSpec.from_task(
                           {"task": task_text, "task_kind": "extract_records",
                            "output_schema": {"type": "array", "items": {"type": "object"}}})))

    def execute(path, **kwargs):
        text = "Package index\nAlpha\nBeta\nGamma"
        return {"answer": [], "error": None, "final_url": "https://example.test/index", "final_text": text,
                "full_text": text, "final_links": [], "requests": [], "evidence": [], "downloads": [], "run_s": 0.01}

    monkeypatch.setattr(sg, "execute", execute)
    monkeypatch.setattr(sg, "reuse_check", lambda *a, **k: None)
    monkeypatch.setattr(sg.llm, "call", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no model call expected")))
    task = {"id": "abs", "site": site, "start_url": "https://example.test/index", "task": task_text,
            "task_kind": "extract_records", "output_schema": {"type": "array", "items": {"type": "object"}}}
    out = sg.solve_script(task, "model", reuse=True, legacy=False)
    assert out["verified"] is True and out["reuse"] == "exact" and out["answer"] == []
    assert out["llm_calls"] == 0


def test_unreflectable_metric_slot_is_demoted_but_reflectable_entity_is_not():
    url = "https://example.test/downloads"
    text = "Alpha downloads\n42"
    res = {"answer": "42", "final_url": url, "final_title": "Alpha downloads", "final_primary_heading": "Alpha downloads",
           "final_text": text, "full_text": text, "final_links": [], "requests": []}
    sig = {"_final_url": url, "_start_url": url, "_url_slot_map": {}}
    params = {"package": "Alpha", "metric": "the total download count"}
    paths = sg._donor_slot_reflection_paths(params, res, sig, url)
    assert "package" in paths and "metric" not in paths
    assert sg._prose_or_metric_slot_value("the total download count")
    assert not sg._prose_or_metric_slot_value("Alpha")


def test_verbatim_ws_in_matches_tab_separated_table_rows_strictly():
    page = "Branch\tInitial Release\n8.3\t23 Nov 2023\n8.2\t8 Dec 2022"
    assert sg._verbatim_ws_in("8.3 23 Nov 2023", page)
    assert not sg._verbatim_ws_in("8.3 23 nov 2023", page)
    assert not sg._verbatim_ws_in("99.9 1 Jan 2099", page)
    res = {"answer": {"found": False, "absent_target": "99.9", "evidence_span": "8.3 23 Nov 2023"},
           "error": None, "final_url": "https://example.test/versions", "final_text": page, "full_text": page,
           "final_links": [], "requests": []}
    assert sg.grounding(res, "example.test") is None


def test_observe_text_compacts_links_and_text_under_tight_limit():
    links = [(f"Link {i}", f"https://example.test/p{i}") for i in range(40)]
    res = {"answer": "target_val", "final_url": "https://example.test/", "final_title": "Title",
           "final_links": links, "final_controls": [f"Btn {i}" for i in range(20)],
           "final_text": "Heading\n" + ("filler " * 600) + " target_val end"}
    tight = sg.observe_text(res, limit=1800)
    wide = sg.observe_text(res, limit=6000)
    assert "Link 5" in tight and "Link 10" not in tight
    assert "target_val" in tight
    assert len(tight) < len(wide)


def test_absence_target_matches_tolerates_filler_nouns_but_rejects_wrong_entity_or_version():
    task = {"task": "On the PHP supported versions page, check whether PHP 99.9 is listed."}
    assert sg._absence_target_matches("PHP 99.9", task)
    assert sg._absence_target_matches("PHP branch 99.9", task)
    assert sg._absence_target_matches("PHP version 99.9", task)
    assert not sg._absence_target_matches("PHP 8.3", task)
    assert not sg._absence_target_matches("Python 99.9", task)


def test_fast_write_model_used_on_contextual_shot_one_and_escalates_on_repair(monkeypatch, tmp_path):
    seen = []

    def fake_llm(model, system, user, **kw):
        if system == sg.WRITER:
            seen.append(("write", model, kw.get("effort")))
            return {"json": {"shape": "read value", "params": {}, "code": "def run(page, params):\n    return '42'\n"},
                    "text": "{}", "usd": 0, "latency_s": 0}
        verdict = "fail" if sum(1 for k, _, _ in seen if k == "verify") == 0 else "pass"
        seen.append(("verify", model, kw.get("effort")))
        return {"json": {"verdict": verdict, "answer_span": "42", "reason": "retry"},
                "text": "{}", "usd": 0, "latency_s": 0}

    monkeypatch.setenv("ATLAS_FAST_WRITE_MODEL", "fast-writer")
    monkeypatch.setattr(sg, "OUT", tmp_path)
    monkeypatch.setattr(sg.llm, "call", fake_llm)
    monkeypatch.setattr(sg, "execute", lambda path, **kw: {"answer": "42", "error": None,
        "final_url": "https://example.test/", "final_text": "value 42", "full_text": "value 42",
        "final_links": [], "requests": [], "evidence": [], "downloads": [], "run_s": 0.01})
    monkeypatch.setattr(sg, "map_context", lambda *a, **k: "Start-page live structure:\n  title: x")
    monkeypatch.setattr(sg.store, "get", lambda site, version=None: _map())
    out = sg.solve_script({"task": "Read the value", "site": "example.test", "start_url": "https://example.test/",
                           "id": "fast-escalate"}, "full-writer", max_writes=2, reuse=False)
    assert out["verified"] is True
    assert [row for row in seen if row[0] == "write"] == [
        ("write", "fast-writer", "low"),
        ("write", "full-writer", "medium"),
    ]


def test_focused_verify_excerpt_stays_compact_for_large_record_listings():
    rows = [{"name": f"row-{i:03d}", "size": str(i)} for i in range(30)]
    text = "\n".join(part for i in range(30)
                     for part in ("filler " + "x" * 400, f"row-{i:03d} size {i}"))
    excerpt = sg._focused_verify_excerpt(text, rows, {"task": "extract rows"})
    assert len(excerpt) <= 8000
    assert "row-000" in excerpt and "row-015" in excerpt and "row-029" in excerpt


def test_verified_binding_is_start_url_specific_for_strict_shape_reuse():
    bare, slash = "https://x.test/items/alpha", "https://x.test/items/alpha/"
    binding = {"answer_sig": {"_start_url": bare + "#top"}}
    assert sg._verified_binding_matches_start(binding, slash) is False
    redirected = {"answer_sig": {"_start_url": bare + "#top", "_observed_redirects_v2": [[bare, slash]]}}
    assert sg._verified_binding_matches_start(redirected, slash) is True
    assert sg._verified_binding_matches_start(binding, "https://x.test/items/beta") is False
    assert sg._verified_binding_matches_start({"answer_sig": {}}, "https://x.test/items/alpha") is False
    assert sg._verified_binding_matches_start({"answer_sig": {}}, "") is True
