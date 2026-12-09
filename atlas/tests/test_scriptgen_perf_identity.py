"""Offline regression tests for record identity, focused verification, and verified-param reuse."""
import http.server
import json
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from atlas import automap, crawl, rt, store  # noqa: E402
from atlas import compiled, scriptgen as sg  # noqa: E402


def test_rt_record_identity_helpers_bind_table_selector_and_enforce_rules(monkeypatch):
    monkeypatch.setenv("ATLAS_PARAMS", '{"table_id": "table1", "page": "2"}')
    assert rt._record_selector_locator("#table1 tbody tr") == "#table1"
    assert rt._selector_param_match("#table1 tbody tr", "table1")
    bad = {"param": "page", "value": "2", "kind": "url_query", "locator": "page"}
    assert rt._clean_record_binding(bad) is None
    good = rt._clean_record_binding({"param": "table_id", "value": "table1",
                                     "kind": "dom_selector", "locator": "#table1"})
    assert good["locator"] == "#table1"


def test_record_identity_rules_duplicate_query_and_hash_route():
    url = "https://x.test/items/Science?b=1&b=2&category=Science&limit=20#/items/Science?category=Science"
    identity = sg._build_record_identity(
        {"final_url": url, "answer": "42", "final_title": "Science", "final_text": "Science"},
        {"category": "Science", "limit": "20"})
    assert identity["schema"] == "atlas.record_identity/v1"
    assert identity["canonical_url"].index("b=1") < identity["canonical_url"].index("b=2")
    assert "#/items/Science" in identity["canonical_url"]
    assert not any(b["kind"] in {"row", "donor_url"} or b["locator"] in {"row", "donor_url"}
                   for b in identity["bindings"])
    assert not any(b["kind"] == "url_query" and b["locator"] == "limit" for b in identity["bindings"])
    assert any(b["kind"] == "hash_route" for b in identity["bindings"])
    assert rt._canonical_record_url("HTTPS://X.TEST.:443/items/42?a=1&a=2#/items/42?lang=en&x=1&x=2") == (
        "https://x.test/items/42?a=1&a=2#/items/42?lang=en&x=1&x=2")
    assert rt._canonical_record_url("https://x.test/items/42?a=1#description") == "https://x.test/items/42?a=1"


def test_dom_selector_binding_satisfies_slot_reflection():
    res = {"final_url": "https://x.test/", "answer": "42",
           "record_identity": {"schema": "atlas.record_identity/v1", "bindings": [
               {"param": "table_id", "value": "table1", "kind": "dom_selector", "locator": "#table1"}]}}
    assert sg._target_identity_path("table1", res, key="table_id") == "dom_selector"


def test_verified_param_binding_round_trip_and_map_invalidation(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "store.db")
    monkeypatch.setattr(store, "DB_URL", None)
    params = {"category": "Science"}
    script = tmp_path / "shape.py"
    script.write_text("def run(page, params):\n    return '42'\n", encoding="utf-8")
    key = store.save_shape("x.test", "count {category} books", None, {"category": "Mystery"}, str(script),
                           {"kind": "text"}, "count Mystery books")
    assert key
    assert store.save_verified_param_binding("x.test", key, "", params, {"kind": "text"}, "tpl", None)
    row = store.get_verified_param_binding("x.test", key, "", params)
    assert row and row["answer_sig"] == {"kind": "text"} and row["verifier_tightened"] is False
    version = store.save("x.test", {"schema": "atlas/0.1", "site": "x.test", "base_url": "https://x.test/", "created_at": store.now(),
                          "templates": [], "connectors": [], "site_actions": [], "pages": [], "links": []}, None, [], 0.0)
    store.activate("x.test", version, reason="test")
    assert store.get_verified_param_binding("x.test", key, "", params) is None


def test_focused_verify_excerpt_preserves_answer_span_bounded():
    doc = "Header title\n" + ("filler " * 14000) + "needle answer span" + (" tail" * 4000)
    excerpt = sg._focused_verify_excerpt(doc, "needle answer span", {"task": "find the needle answer"})
    assert len(excerpt) <= 12000
    assert "needle answer span" in excerpt
    assert excerpt.startswith("Header title")


def test_fast_automap_readonly_timing_defaults():
    cfg = automap.fast_crawl_config({"delay_s": 0.7})
    assert cfg["settle_ms"] == 450 and cfg["verify_settle_ms"] == 450 and cfg["delay_s"] == 0.1


def test_verified_non_donor_shape_replay_becomes_zero_llm(monkeypatch, tmp_path):
    script = tmp_path / "shape.py"
    script.write_text("def run(page, params):\n    return '42'\n", encoding="utf-8")
    version = store.save("x.test", {"schema": "atlas/0.1", "site": "x.test", "base_url": "https://x.test/",
                                    "created_at": store.now(),
                                    "templates": [{"id": "category", "name": "category", "purpose": "record", "patterns": ["/category/{category}"], "regexes": [r"^/category/[^/]+$"]}],
                                    "connectors": [], "site_actions": [], "pages": [], "links": []}, None, [], 0.0)
    store.activate("x.test", version, reason="test")
    key = store.save_shape("x.test", "count {category} books", None, {"category": "Mystery"}, str(script),
                           {**sg.answer_sig("42"), "_final_url": "https://x.test/category/Mystery"},
                           "count Mystery books")
    assert key
    calls = []

    def fake_llm(model, system, user, **kw):
        calls.append(system)
        return {"json": {"verdict": "pass", "answer_span": "42"}, "text": "{}", "usd": 0, "latency_s": 0}

    def fake_execute(path, **kw):
        text = "Science books 42"
        return {"answer": "42", "error": None, "final_url": "https://x.test/category/Science",
                "final_title": "Science", "final_text": text, "full_text": text, "final_links": [],
                "requests": [], "evidence": [], "downloads": [], "run_s": 0.01}

    monkeypatch.setattr(sg, "OUT", tmp_path / "gen")
    monkeypatch.setattr(sg.llm, "call", fake_llm)
    monkeypatch.setattr(sg, "execute", fake_execute)
    real_binding_lookup = store.get_verified_param_binding
    lookup_shas = []

    def checking_binding_lookup(*args, **kwargs):
        lookup_shas.append(kwargs.get("expected_code_sha256"))
        return real_binding_lookup(*args, **kwargs)

    monkeypatch.setattr(store, "get_verified_param_binding", checking_binding_lookup)
    base = {"site": "x.test", "start_url": "https://x.test/", "task_kind": "extract_value"}
    first = sg.solve_script({**base, "id": "one", "task": "count science books",
                             "forced_params": {"category": "Science"}}, "model",
                            reuse=True, legacy=False, shape_id=key)
    assert first["verified"] is True and first["reuse"] == "shape" and len(calls) == 1
    binding = store.get_verified_param_binding("x.test", key, "", {"category": "Science"},
                                               expected_code_sha256=store._code_sha(store.read_code(str(script))))
    assert binding and binding["verifier_tightened"] is False

    calls.clear()
    second = sg.solve_script({**base, "id": "two", "task": "total science books",
                              "forced_params": {"category": "Science"}}, "model",
                             reuse=True, legacy=False, shape_id=key)
    assert second["verified"] is True and second["reuse"] == "verified_params"
    assert second["llm_calls"] == 0 and calls == []
    assert lookup_shas and all(sha == store._code_sha(store.read_code(str(script))) for sha in lookup_shas)

    store.save_verified_param_binding("x.test", key, "", {"category": "Science"}, binding["answer_sig"],
                                      binding["final_template"], binding["map_version"],
                                      record_identity=binding["record_identity"], verifier_tightened=True)
    calls.clear()
    third = sg.solve_script({**base, "id": "three", "task": "science book count",
                             "forced_params": {"category": "Science"}}, "model",
                            reuse=True, legacy=False, shape_id=key)
    assert third["verified"] is True and third["reuse"] == "shape" and len(calls) == 1


def test_rt_bind_record_and_automatic_dom_selector_observation(monkeypatch):
    explicit = []
    monkeypatch.setattr(rt._RECORD_OBS, "bind_record",
                        lambda **kw: explicit.append(kw) or 0, raising=False)
    assert rt.bind_record(selector="#table1", record_key="row-1", bindings=[
        {"param": "table_id", "value": "table1", "kind": "dom_selector", "locator": "#table1"}]) == 0
    assert explicit[0]["selector"] == "#table1"

    seen = []
    monkeypatch.setattr(rt._RECORD_OBS, "dom_selector",
                        lambda raw, locator: seen.append((raw, locator)), raising=False)
    monkeypatch.setattr(rt, "ev", lambda page, js, args: "cell")
    assert rt.read_field(object(), "#table1 td") == "cell"
    assert seen == [("#table1 td", "#table1")]


def test_execution_receipt_serializes_record_identity():
    from atlas.contract import ExecutionReceipt
    identity = {"schema": "atlas.record_identity/v1", "source_url": "https://x.test/a",
                "canonical_url": "https://x.test/a", "bindings": []}
    receipt = ExecutionReceipt(task_id="s", status="ok", record_identity=identity)
    roundtrip = ExecutionReceipt.from_dict(receipt.to_dict())
    assert roundtrip.record_identity == identity


def test_map_context_compacts_to_directly_matched_templates():
    templates = []
    for i in range(8):
        templates.append({"id": f"t{i}", "name": f"t{i}", "purpose": "x" * 200, "regexes": [rf"^/p{i}"], "patterns": [f"/p{i}"],
                          "examples": [f"https://x.test/p{i}"], "kv": [], "forms": [], "fields": [], "lists": [],
                          "stability": 1.0})
    m = {"site": "x.test", "base_url": "https://x.test/", "version": 1, "templates": templates,
         "pages": [], "links": [], "connectors": [{"id": "c0", "from": "t0", "to": "t1", "name": "next", "link_sel": "a",
                                                  "labelled": True, "sample_texts": []}],
         "site_actions": []}
    ctx = sg.map_context(m, "read value", "https://x.test/p0")
    assert "- t0:" in ctx and "- t1:" in ctx and "- t7:" not in ctx


def test_prewarm_worker_called_before_first_cold_write(monkeypatch, tmp_path):
    events = []

    def fake_prewarm():
        events.append("prewarm")

    def fake_llm(model, system, user, **kw):
        if system == sg.WRITER:
            events.append("write")
            return {"json": {"shape": "read value", "params": {},
                             "code": "def run(page, params):\n    return '42'\n"},
                    "text": "{}", "usd": 0, "latency_s": 0}
        return {"json": {"verdict": "pass", "answer_span": "42"}, "text": "{}", "usd": 0, "latency_s": 0}

    monkeypatch.setattr(sg.runtime_module, "prewarm_worker", fake_prewarm, raising=False)
    monkeypatch.setattr(sg, "OUT", tmp_path / "gen")
    monkeypatch.setattr(sg.llm, "call", fake_llm)
    monkeypatch.setattr(sg, "execute", lambda path, **kw: {
        "answer": "42", "error": None, "final_url": "https://x.test/", "final_text": "42", "full_text": "42",
        "final_links": [], "requests": [], "evidence": [], "downloads": [], "run_s": 0.01})
    monkeypatch.setattr(sg, "map_context", lambda *a, **k: "map")
    monkeypatch.setattr(sg.store, "get", lambda site, version=None: {"site": site, "version": 1, "templates": [],
                                                                     "pages": [], "links": [], "connectors": [],
                                                                     "site_actions": []})
    out = sg.solve_script({"id": "cold", "site": "x.test", "start_url": "https://x.test/", "task": "read value"},
                          "model", reuse=False)
    assert out["verified"] is True
    assert events[:2] == ["prewarm", "write"]


def test_prewarm_worker_starts_before_automap(monkeypatch, tmp_path):
    events = []

    def fake_prewarm():
        events.append("prewarm")

    def fake_ensure_map(site, start, **kw):
        events.append("automap")
        return {"site": site, "base_url": start, "version": 1, "templates": [], "pages": [], "links": [],
                "connectors": [], "site_actions": []}, {"mapped": False, "reused": True}

    def fake_llm(model, system, user, **kw):
        if system == sg.WRITER:
            events.append("write")
            return {"json": {"shape": "read value", "params": {},
                             "code": "def run(page, params):\n    return '42'\n"},
                    "text": "{}", "usd": 0, "latency_s": 0}
        return {"json": {"verdict": "pass", "answer_span": "42"}, "text": "{}", "usd": 0, "latency_s": 0}

    monkeypatch.setattr(sg.runtime_module, "prewarm_worker", fake_prewarm, raising=False)
    monkeypatch.setattr(automap, "ensure_map", fake_ensure_map)
    monkeypatch.setattr(sg, "OUT", tmp_path / "gen")
    monkeypatch.setattr(sg.llm, "call", fake_llm)
    monkeypatch.setattr(sg, "execute", lambda path, **kw: {
        "answer": "42", "error": None, "final_url": "https://x.test/", "final_text": "42", "full_text": "42",
        "final_links": [], "requests": [], "evidence": [], "downloads": [], "run_s": 0.01})
    monkeypatch.setattr(sg, "map_context", lambda *a, **k: "map")
    monkeypatch.setattr(sg.store, "get", lambda site, version=None: None)
    out = sg.solve_script({"id": "cold-map", "site": "x.test", "start_url": "https://x.test/",
                           "task": "read value"}, "model", reuse=False)
    assert out["verified"] is True
    assert events[:3] == ["prewarm", "automap", "write"]


def test_static_http_bootstrap_marks_readonly_audit_clean(monkeypatch, tmp_path):
    monkeypatch.setenv("ATLAS_AUTOMAP_FAST", "1")
    monkeypatch.setattr(store, "DB", tmp_path / "store.db")
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setattr(store, "EXPORT", tmp_path / "maps")
    monkeypatch.setattr(store, "EXPORT_PRIVATE", tmp_path / "maps_private")
    html = ("<html><body><main><h1>Static record index</h1><p>" + "visible text " * 20 +
            "</p><a href='/next'>next</a></main></body></html>")
    monkeypatch.setattr(automap.siteprobe, "probe", lambda url, **kw: {
        "url": url, "final_url": url, "status": 200, "verdict": "ok", "error": "",
        "body_text": html, "content_type": "text/html"})
    from atlas import sites
    monkeypatch.setattr(sites, "_AUTO_DIR", tmp_path / "sites_auto")
    monkeypatch.setattr(automap._crawl.Robots, "allowed", lambda self, url: True)
    monkeypatch.setattr(automap._crawl.Robots, "delay", lambda self, url: 0.0)

    def fake_mapper(site):
        version = store.save(site, {"schema": "atlas/0.1", "site": site, "base_url": f"https://{site}/",
                                    "created_at": store.now(), "templates": [], "connectors": [],
                                    "site_actions": [], "pages": [], "links": []}, None, [], 0.0)
        store.activate(site, version, reason="test")
        return {"cost": 0.0, "verify_audit": {"complete": True, "write_requests": 0, "clean": True}}

    _m, info = automap.ensure_map("static-bootstrap.test", "https://static-bootstrap.test/start",
                                  mapper=fake_mapper, log=lambda *a: None)
    assert info["fast_bootstrap"] == "single_page_http"
    assert info["readonly_audit_clean"] is True


def test_live_template_verification_write_blocks_readonly_audit_clean(monkeypatch, tmp_path):
    monkeypatch.setenv("ATLAS_AUTOMAP_FAST", "1")
    monkeypatch.setattr(store, "DB", tmp_path / "store.db")
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setattr(store, "EXPORT", tmp_path / "maps")
    monkeypatch.setattr(store, "EXPORT_PRIVATE", tmp_path / "maps_private")
    from atlas import mapper as mapper_mod, sites
    monkeypatch.setattr(mapper_mod, "DATA", tmp_path)
    monkeypatch.setattr(sites, "_AUTO_DIR", tmp_path / "sites_auto")
    site = "verify-write.test"
    clean_crawl = {"pages": [{"method": "GET", "url": f"https://{site}/"}],
                   "crawl_audit": {"complete": True, "total_requests": 2, "write_requests": 0}}
    (tmp_path / f"crawl_{site}.json").write_text(__import__("json").dumps(clean_crawl), encoding="utf-8")
    monkeypatch.setattr(automap.siteprobe, "probe", lambda url, **kw: {
        "url": url, "final_url": url, "status": 200, "verdict": "ok", "error": "",
        "body_text": "<html><body><p>ok</p></body></html>", "content_type": "text/html"})
    monkeypatch.setattr(automap._crawl.Robots, "allowed", lambda self, url: True)
    monkeypatch.setattr(automap._crawl.Robots, "delay", lambda self, url: 0.0)

    def dirty_verify_mapper(site_name):
        version = store.save(site_name, {"schema": "atlas/0.1", "site": site_name, "base_url": f"https://{site_name}/",
                                         "created_at": store.now(), "templates": [], "connectors": [],
                                         "site_actions": [], "pages": [], "links": []}, None, [], 0.0)
        store.activate(site_name, version, reason="test")
        return {"cost": 0.0, "verify_audit": {"complete": True, "write_requests": 1, "clean": False}}

    _m, info = automap.ensure_map(site, f"https://{site}/start", mapper=dirty_verify_mapper, log=lambda *a: None)
    assert info.get("readonly_audit_clean") is not True


def test_crawl_readonly_audit_is_positive_and_fail_closed(tmp_path, monkeypatch):
    from atlas import mapper as mapper_mod
    monkeypatch.setattr(mapper_mod, "DATA", tmp_path)
    site = "audit.test"
    clean = {"pages": [{"method": "GET", "url": f"https://{site}/"}],
             "crawl_audit": {"complete": True, "total_requests": 2, "write_requests": 0}}
    (tmp_path / f"crawl_{site}.json").write_text(__import__("json").dumps(clean), encoding="utf-8")
    assert automap._crawl_readonly_audit_clean(site) is True
    dirty = {"crawl_audit": {"complete": True, "total_requests": 2, "write_requests": 1}}
    (tmp_path / f"crawl_{site}.json").write_text(__import__("json").dumps(dirty), encoding="utf-8")
    assert automap._crawl_readonly_audit_clean(site) is False
    (tmp_path / f"crawl_{site}.json").write_text('{"crawl_audit": {"complete": false, "total_requests": 2, "write_requests": 0}}', encoding="utf-8")
    assert automap._crawl_readonly_audit_clean(site) is False


def test_verify_input_uses_focused_excerpt_for_huge_page(monkeypatch):
    seen = []
    monkeypatch.setattr(sg.llm, "call", lambda model, system, user, **kw: seen.append(user) or {
        "json": {"verdict": "pass", "answer_span": "needle\n  answer span"}, "text": "{}", "usd": 0, "latency_s": 0})
    page = "Header title\n" + ("filler text\n" * 9000) + "needle\n  answer span" + (" tail\n" * 4000)
    res = {"answer": "needle answer span", "error": None, "final_url": "https://x.test/", "final_title": "Header",
           "final_text": page, "full_text": "", "final_links": [], "requests": []}
    vj = sg._verify({"task": "find the needle answer span", "id": "focus"}, res, "gpt-6.1-sol",
                    lambda *a: None, {"errors": []}, "test")
    assert vj["verdict"] == "pass"
    assert len(seen) == 1 and "needle\n  answer span" in seen[0]
    assert len(seen[0]) < len(page) // 3


def test_verified_param_sig_mismatch_falls_back_to_verifier(monkeypatch, tmp_path):
    script = tmp_path / "shape.py"
    script.write_text("def run(page, params):\n    return '42'\n", encoding="utf-8")
    version = store.save("x.test", {"schema": "atlas/0.1", "site": "x.test", "base_url": "https://x.test/",
                                    "created_at": store.now(), "templates": [], "connectors": [],
                                    "site_actions": [], "pages": [], "links": []}, None, [], 0.0)
    store.activate("x.test", version, reason="test")
    key = store.save_shape("x.test", "count {category} books", None, {"category": "Mystery"}, str(script),
                           {**sg.answer_sig("42"), "_final_url": "https://x.test/category/Mystery"},
                           "count Mystery books")
    calls = []
    current = {"answer": "42"}

    def fake_llm(model, system, user, **kw):
        calls.append(system)
        return {"json": {"verdict": "pass", "answer_span": current["answer"]}, "text": "{}", "usd": 0, "latency_s": 0}

    def fake_execute(path, **kw):
        text = f"Science books {current['answer']}"
        return {"answer": current["answer"], "error": None, "final_url": "https://x.test/category/Science",
                "final_title": "Science", "final_text": text, "full_text": text, "final_links": [],
                "requests": [], "evidence": [], "downloads": [], "run_s": 0.01}

    monkeypatch.setattr(sg, "OUT", tmp_path / "gen")
    monkeypatch.setattr(sg.llm, "call", fake_llm)
    monkeypatch.setattr(sg, "execute", fake_execute)
    base = {"site": "x.test", "start_url": "https://x.test/", "task_kind": "extract_value",
            "forced_params": {"category": "Science"}}
    first = sg.solve_script({**base, "id": "sig-one", "task": "count science books"}, "model",
                            reuse=True, legacy=False, shape_id=key)
    assert first["verified"] is True and len(calls) == 1

    calls.clear()
    current["answer"] = "12345678901234567890"  # exact-only length drift: nonexact shape evidence still holds
    second = sg.solve_script({**base, "id": "sig-two", "task": "total science books"}, "model",
                             reuse=True, legacy=False, shape_id=key)
    assert second["verified"] is True and second["reuse"] == "shape"
    assert len(calls) == 1


def test_verified_param_binding_is_pinned_to_shape_code_hash(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "store.db")
    monkeypatch.setattr(store, "DB_URL", None)
    script = tmp_path / "shape.py"
    script.write_text("def run(page, params):\n    return '42'\n", encoding="utf-8")
    key = store.save_shape("x.test", "count {category} books", None, {"category": "Mystery"}, str(script),
                           {"kind": "text"}, "count Mystery books")
    old_sha = store._code_sha(store.read_code(str(script)))
    params = {"category": "Science"}
    assert store.save_verified_param_binding("x.test", key, "", params, {"kind": "text"}, "tpl", None,
                                             expected_code_sha256=old_sha)
    assert store.get_verified_param_binding("x.test", key, "", params, expected_code_sha256=old_sha)
    assert store.get_verified_param_binding("x.test", key, "", params, expected_code_sha256="0" * 64) is None
    script.write_text("def run(page, params):\n    return '43'\n", encoding="utf-8")
    assert store.save_shape("x.test", "count {category} books", None, {"category": "Mystery"}, str(script),
                            {"kind": "text"}, "count Mystery books") == key
    assert store.get_verified_param_binding("x.test", key, "", params) is None
    assert not store.save_verified_param_binding("x.test", key, "", params, {"kind": "text"}, "tpl", None,
                                                 expected_code_sha256=old_sha)


def test_compiled_build_reuses_fresh_siteprobe_get_and_replay_fetches_live(monkeypatch):
    import time
    from atlas import compiled, siteprobe
    url = "https://cache.test/item/42"
    html_text = '<html><body><main><p>Answer</p></main></body></html>'
    siteprobe._CACHE.clear()
    siteprobe._CACHE[url] = (time.time(), {"url": url, "final_url": url, "status": 200,
                                           "content_type": "text/html", "body_text": html_text})
    calls = []

    def counting_fetch(u, *a, **kw):
        calls.append(u)
        return html_text, u, 200

    monkeypatch.setattr(compiled, "fetch", counting_fetch)
    code = "def run(page, params):\n    return read_field(page, 'main')\n"
    entry, why = compiled.compile_one(code, url, "Answer", requests=[["GET", url, True, False]],
                                      site="cache.test", allowed_hosts=["cache.test"], auth_state="anon",
                                      effect_class="read_only")
    assert why == "ok" and entry and calls == []
    assert compiled.replay(entry)["answer"] == "Answer"
    assert calls == [url]
    siteprobe._CACHE.clear()


def test_reasoning_writer_effort_low_first_shot_and_medium_repair(monkeypatch, tmp_path):
    efforts = []

    def fake_llm(model, system, user, **kw):
        if system == sg.WRITER:
            efforts.append(kw.get("effort"))
            return {"json": {"shape": "read value", "params": {},
                             "code": "def run(page, params):\n    return '42'\n"},
                    "text": "{}", "usd": 0, "latency_s": 0}
        return {"json": {"verdict": "fail", "why": "try again"}, "text": "{}", "usd": 0, "latency_s": 0}

    monkeypatch.delenv("ATLAS_WRITE_EFFORT", raising=False)
    monkeypatch.setenv("ATLAS_WRITE_RETRIES", "2")
    monkeypatch.setattr(sg, "OUT", tmp_path / "gen")
    monkeypatch.setattr(sg.llm, "call", fake_llm)
    monkeypatch.setattr(sg, "execute", lambda path, **kw: {
        "answer": "42", "error": None, "final_url": "https://x.test/", "final_text": "42", "full_text": "42",
        "final_links": [], "requests": [], "evidence": [], "downloads": [], "run_s": 0.01})
    monkeypatch.setattr(sg, "map_context", lambda *a, **k: "map")
    monkeypatch.setattr(sg.store, "get", lambda site, version=None: {"site": site, "version": 1, "templates": [],
                                                                     "pages": [], "links": [], "connectors": [],
                                                                     "site_actions": []})
    sg.solve_script({"id": "effort", "site": "x.test", "start_url": "https://x.test/", "task": "read value"},
                    "gpt-6.2-sol", reuse=False)
    assert efforts[:2] == ["low", "medium"]


# --- Round 2 review regressions (#6, #9, #12, #14, #16) ---------------------------------------------------------

@pytest.fixture(scope="module")
def identity_browser():
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            yield browser
        finally:
            browser.close()


@pytest.fixture
def identity_site():
    pages = {
        "/first": b'<html><body><main><h1>First</h1><table id="table1"><tr><td>first cell</td></tr></table></main></body></html>',
        "/final": b'<html><body><main><h1>Final</h1><table id="table1"><tr><td>final cell</td></tr></table></main></body></html>',
        "/empty": b'<html><body><main><h1>Empty</h1><table><tr><td></td></tr></table></main></body></html>',
    }

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            body = pages.get(self.path.split("?", 1)[0], b"<html><body>missing</body></html>")
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


def _identity_run(browser, monkeypatch, base, body):
    monkeypatch.setenv("ATLAS_EFFECT_CLASS", "read_only")
    monkeypatch.setenv("ATLAS_PARAMS", json.dumps({
        "table_id": "table1", "__atlas_allowed_host": base.split("//", 1)[1],
        "__max_external_operations": 0}))

    def run(page):
        return body(page)

    out = rt.run_in_browser(browser, run)
    assert out["error"] is None
    return out


def test_rt_dom_identity_uses_only_final_document_and_never_matches_locator_text(
        identity_browser, identity_site, monkeypatch):
    def stale_then_final(page):
        page.goto(identity_site + "/first", wait_until="domcontentloaded")
        assert rt.read_field(page, "#table1 td") == "first cell"
        page.goto(identity_site + "/final", wait_until="domcontentloaded")
        return "done"

    stale = _identity_run(identity_browser, monkeypatch, identity_site, stale_then_final)
    assert "record_identity" not in stale  # the first document's observation is not relabeled as final

    def explicit_self_match(page):
        page.goto(identity_site + "/final", wait_until="domcontentloaded")
        rt.bind_record(page=page, selector="#table1 td",
                       bindings=[{"param": "table_id", "value": "table1", "kind": "dom_selector",
                                  "locator": "#table1"}])
        return "done"

    explicit = _identity_run(identity_browser, monkeypatch, identity_site, explicit_self_match)
    rows = (explicit.get("record_identity") or {}).get("bindings") or []
    assert not any(row.get("kind") == "dom_selector" for row in rows)  # #table1 is not in the td's observed text


def test_rt_dom_identity_skips_missing_and_empty_selector_observations(
        identity_browser, identity_site, monkeypatch):
    def missing_and_empty(page):
        page.goto(identity_site + "/empty", wait_until="domcontentloaded")
        try:
            rt.read_field(page, "#missing")
        except RuntimeError:
            pass
        assert rt.read_field(page, "table td") == ""
        return "done"

    out = _identity_run(identity_browser, monkeypatch, identity_site, missing_and_empty)
    assert "record_identity" not in out


def test_exact_repeat_enforces_verified_binding_template_and_record_identity(monkeypatch, tmp_path):
    monkeypatch.setenv("ATLAS_PATCH", "0")
    script = tmp_path / "script.py"
    script.write_text("def run(page, params):\n    return '42'\n", encoding="utf-8")
    conn = store.conn()
    version = store.save("x.test", {
        "site": "x.test", "base_url": "https://x.test/", "version": 0,
        "templates": [{"id": "category", "regexes": [r"^/category/"], "kind": "category"}],
        "connectors": [], "site_actions": [], "pages": [], "links": []}, None, [], 0)
    conn.execute("INSERT OR REPLACE INTO active VALUES ('x.test', ?, 'now', 'test')", (version,))
    conn.commit()
    donor_sig = {**sg.answer_sig("42"), "_final_url": "https://x.test/category/Mystery",
                 "_url_slot_map": {"category": {"path": [2]}}}
    key = store.save_shape("x.test", "count {category} books", None, {"category": "Mystery"}, str(script),
                           donor_sig, "count Mystery books")
    calls = []
    current = {"answer": "42", "url": "https://x.test/category/Science", "title": "Science",
               "text": "Science books 42"}

    def fake_llm(model, system, user, **kw):
        calls.append(system)
        return {"json": {"verdict": "pass", "answer_span": "42", "reason": "ok", "next": ""},
                "text": "", "usd": 0.001, "latency_s": 0.01}

    def fake_execute(path, **kw):
        return {"answer": current["answer"], "error": None, "final_url": current["url"],
                "final_title": current["title"], "final_text": current["text"], "full_text": current["text"],
                "final_links": [], "requests": [], "evidence": [], "downloads": [], "run_s": 0.01}

    monkeypatch.setattr(sg, "OUT", tmp_path / "gen")
    monkeypatch.setattr(sg.llm, "call", fake_llm)
    monkeypatch.setattr(sg, "execute", fake_execute)
    real_http_replay = sg._http_replay
    http_bindings = []

    def capture_http(*args, **kwargs):
        http_bindings.append(kwargs.get("verified_binding"))
        return real_http_replay(*args, **kwargs)

    monkeypatch.setattr(sg, "_http_replay", capture_http)
    base = {"site": "x.test", "start_url": "https://x.test/", "task_kind": "extract_value"}
    task = {**base, "id": "exact", "task": "count science books", "forced_params": {"category": "Science"}}
    first = sg.solve_script(task, "model", reuse=True, legacy=False, shape_id=key)
    assert first["verified"] is True and first["reuse"] == "shape"
    binding = store.get_verified_param_binding("x.test", key, "", {"category": "Science"})
    assert binding and binding.get("record_identity")

    calls.clear()
    exact = sg.solve_script(task, "model", reuse=True, legacy=False, shape_id=key)
    assert exact["verified"] is True and exact["reuse"] in {"exact", "exact_http"}
    assert calls == [] and http_bindings and http_bindings[0] is not None

    original_final_template = sg.final_template
    monkeypatch.setattr(sg, "final_template", lambda m, url: "other-template")
    blocked = sg.solve_script(task, "model", reuse=True, legacy=False, shape_id=key)
    assert blocked["verified"] is False
    assert any("verified binding final template" in e for e in blocked["errors"]), blocked["errors"]

    monkeypatch.setattr(sg, "final_template", original_final_template)
    current.update({"title": "Other", "text": "Other books 42"})
    blocked = sg.solve_script(task, "model", reuse=True, legacy=False, shape_id=key)
    assert blocked["verified"] is False
    assert any("record identity" in e for e in blocked["errors"]), blocked["errors"]


def test_exact_http_replay_enforces_verified_binding_before_zero_llm_accept(monkeypatch):
    params = {"category": "Science"}
    res = {"answer": "42", "error": None, "final_url": "https://x.test/category/Science",
           "final_title": "Science", "final_text": "Science books 42", "full_text": "Science books 42",
           "final_links": [], "requests": [], "requests_truncated": False}
    binding = {"answer_sig": {"kind": "text", "len": 2, "fix": {}}, "final_template": "category",
               "record_identity": sg._build_record_identity(res, params)}
    ix = {"key": "shape", "params": params, "answer_sig": {"fix": {}},
          "shape_code_sha": "x" * 64, "shape_map_version": None}
    monkeypatch.setattr(store, "compiled_for", lambda *a, **k: {"uses": 0})
    monkeypatch.setattr(compiled, "replay", lambda cx: dict(res))
    monkeypatch.setattr(sg, "final_template", lambda m, url: "other-template")

    monkeypatch.setattr(store, "compiled_used", lambda *a, **k: (_ for _ in ()).throw(AssertionError("accepted")))
    out = {"errors": []}
    got = sg._http_replay({"task": "count science books"}, "x.test", {"templates": []}, ix, out,
                          lambda *a: None, verified_binding=binding)
    assert got is None
    assert any("verified binding final template" in e for e in out["errors"])


def test_crawl_audit_is_context_scoped_and_same_site_telemetry_post_is_a_write():
    audit = crawl.CrawlRequestAudit("https://shop.example/")

    class Ctx:
        def __init__(self):
            self.handlers = {}

        def on(self, event, handler):
            self.handlers[event] = handler

    class Req:
        method = "POST"
        url = "https://shop.example/telemetry/collect"

    ctx = Ctx()
    audit.attach(ctx)
    assert "request" in ctx.handlers
    ctx.handlers["request"](Req())
    assert audit.write_requests == 1


def test_shape_http_charges_speculative_writer_and_indexes_fresh_answer_signature(monkeypatch, tmp_path):
    monkeypatch.setenv("ATLAS_SPEC", "1")
    monkeypatch.setenv("ATLAS_SPEC_WRITE", "1")
    site = "shop.test"
    donor_task = "What is the price of Sharp Objects?"
    donor_params = {"title": "Sharp Objects"}
    target_params = {"title": "Dark Places"}
    donor_url = "http://shop.test/book/sharp-objects"
    target_url = "http://shop.test/book/dark-places"
    donor_html = '<html><body><main><h1>Sharp Objects</h1><p class="price">A12345</p></main></body></html>'
    target_html = '<html><body><main><h1>Dark Places</h1><p class="price">B234567</p></main></body></html>'

    def fake_fetch(url, timeout=15.0, **kwargs):
        html = donor_html if url == donor_url else target_html if url == target_url else ""
        return html, url, 200 if html else 404

    monkeypatch.setattr(compiled, "fetch", fake_fetch)
    monkeypatch.setattr(sg, "OUT", tmp_path / "gen")
    conn = store.conn()
    conn.execute("INSERT OR REPLACE INTO active VALUES (?, ?, 'now', 'test')", (site, 1))
    conn.commit()
    script = tmp_path / "shape.py"
    script.write_text("def run(page, params):\n"
                      "    slug = params['title'].lower().replace(' ', '-')\n"
                      "    goto(page, 'http://shop.test/book/' + slug)\n"
                      "    return read_field(page, 'p.price')\n", encoding="utf-8")
    donor_sig = {**sg.answer_sig("A12345"), "_final_url": donor_url}
    shape_contract = {"task_kind": "extract_value", "effect_class": "read_only", "start_url": f"http://{site}/"}
    key = store.save_shape(site, "price of the book {title}", None, donor_params, str(script), donor_sig, donor_task,
                           step_contract=shape_contract)
    assert store.index_task(site, donor_task, key, donor_params, donor_sig)
    entry, why = compiled.build(script.read_text(encoding="utf-8"), donor_url, "A12345", params=donor_params,
                                wide=True)
    assert why == "ok"
    assert store.save_compiled(site, donor_task, entry) is True
    monkeypatch.setattr(store, "get", lambda _site: {"site": site, "base_url": f"http://{site}/", "version": 1,
                                                     "templates": [], "pages": [], "links": [],
                                                     "connectors": [], "site_actions": []})
    monkeypatch.setattr(sg, "maybe_compile", lambda *a, **k: None)
    monkeypatch.setattr(sg, "execute", lambda *a, **k: (_ for _ in ()).throw(AssertionError("browser fallback")))
    writer_calls = []

    def fake_llm(model, system, user, **kw):
        if system is sg.VERIFIER:
            return {"json": {"verdict": "pass", "answer_span": "B234567", "reason": "grounded", "next": ""},
                    "text": "", "usd": 0.005, "latency_s": 0.01}
        if system is sg.MATCHER:
            return {"json": {"key": key, "params": target_params, "reason": "slot"}, "text": "",
                    "usd": 0.001, "latency_s": 0.01}
        writer_calls.append(system)
        return {"json": {"shape": "price of the book {title}", "params": target_params,
                         "code": "def run(page, params):\n    return 'unused'\n"},
                "text": "", "usd": 0.0128, "latency_s": 0.01}

    monkeypatch.setattr(sg.llm, "call", fake_llm)
    task = {"id": "target", "site": site, "start_url": f"http://{site}/",
            "task": "Please tell me the cost for Dark Places.", "task_kind": "extract_value"}
    out = sg.solve_script(task, "model", reuse=True, legacy=False)
    assert out["verified"] is True and out["reuse"] == "shape_http" and out["answer"] == "B234567"
    assert writer_calls
    sg.wait_background()
    assert out["spec"]["write_used"] is False and out["wasted_usd"] == pytest.approx(0.0128)
    assert out["usd"] == pytest.approx(0.001 + 0.005 + 0.0128)
    indexed = store.indexed_task(site, task["task"], start_url=task["start_url"])
    assert indexed["task_answer_sig"]["len"] == len("B234567")


def test_reasoning_writer_effort_escalates_after_a_guard_rejected_first_attempt(monkeypatch, tmp_path):
    monkeypatch.setattr(sg, "OUT", tmp_path / "gen")
    conn = store.conn()
    conn.execute("INSERT OR REPLACE INTO active VALUES ('x.test', 1, 'now', 'test')")
    conn.commit()
    monkeypatch.setattr(store, "get", lambda site: {"site": "x.test", "base_url": "https://x.test/", "version": 1,
                                                    "templates": [], "connectors": [], "site_actions": [],
                                                    "pages": [], "links": []})
    monkeypatch.setattr(sg, "map_context", lambda *a: "MAP")
    monkeypatch.setattr(sg, "final_template", lambda m, url: "page")
    efforts = []
    writes = [
        {"shape": "count books", "params": {}, "code": "def run(page, params):\n    x =\n"},
        {"shape": "count books", "params": {}, "code": "def run(page, params):\n    return '42'\n"},
    ]

    def fake_llm(model, system, user, **kw):
        if system is sg.VERIFIER:
            return {"json": {"verdict": "pass", "answer_span": "42", "reason": "ok", "next": ""},
                    "text": "", "usd": 0, "latency_s": 0}
        if system is sg.MATCHER:
            return {"json": {"key": ""}, "text": "", "usd": 0, "latency_s": 0}
        efforts.append(kw.get("effort"))
        return {"json": writes.pop(0), "text": "", "usd": 0, "latency_s": 0}

    monkeypatch.delenv("ATLAS_WRITE_EFFORT", raising=False)
    monkeypatch.setenv("ATLAS_WRITE_RETRIES", "2")
    monkeypatch.setattr(sg.llm, "call", fake_llm)
    monkeypatch.setattr(sg, "execute", lambda path, **kw: {
        "answer": "42", "error": None, "final_url": "https://x.test/", "final_text": "42",
        "full_text": "42", "final_links": [], "requests": [], "evidence": [], "downloads": [], "run_s": 0.01})
    task = {"id": "guard-effort", "site": "x.test", "start_url": "https://x.test/", "task": "count books",
            "task_kind": "extract_value"}
    out = sg.solve_script(task, "gpt-6.1-sol", reuse=False, legacy=False)
    assert out["verified"] is True and out["shots"] == 1
    assert efforts == ["low", "medium"]


def test_shape_http_non_donor_saves_verified_binding_and_preserves_verify_always(monkeypatch, tmp_path):
    from atlas import scriptgen

    monkeypatch.setattr(store, "DB", tmp_path / "store.db")
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setattr(store, "EXPORT", tmp_path / "maps")
    monkeypatch.setattr(store, "EXPORT_PRIVATE", tmp_path / "maps_private")
    monkeypatch.setattr(scriptgen, "OUT", tmp_path / "gen")
    monkeypatch.setenv("ATLAS_HTTP", "1")

    site = "books.test"
    m = {
        "schema": "atlas/0.1", "site": site, "base_url": f"https://{site}/", "version": 1,
        "templates": [{"id": "item", "name": "item", "patterns": [f"https://{site}/items/{{slug}}"],
                       "regexes": [rf"^https://{site}/items/[^/]+$"], "examples": [], "fields": [], "lists": [], "kv": []}],
        "connectors": [], "site_actions": [], "pages": [], "links": [],
    }
    store.save(site, m, None, [], 0.0)
    store.activate(site, 1, reason="test")
    script_path = tmp_path / "gen" / "item.py"
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text(
        "def run(page, params=None):\n    return (params or {}).get('item')\n",
        encoding="utf-8",
    )
    parent_sig = {
        **scriptgen.answer_sig("$19.99"), "fix": {"verify_always": True},
        "_final_url": f"https://{site}/items/alpha", "_start_url": f"https://{site}/items/alpha",
    }
    step_contract = {"effect_class": "read_only", "task_kind": "extract_value", "auth_state": "anon"}
    shape_key = store.save_shape(
        site, "Read price of {item}", "item", {"item": "alpha"}, str(script_path),
        parent_sig, "Read price of alpha", expected_map_version=1, step_contract=step_contract,
    )
    assert shape_key
    monkeypatch.setattr(
        scriptgen, "_compiled_for_shape_binding",
        lambda *_a, **_kw: {"key": shape_key, "uses": 0, "hosts": [site], "compiled": {"url": f"https://{site}/items/{{item}}"}},
    )
    monkeypatch.setattr(scriptgen, "_compiled_entry_hosts_allowed", lambda *_a, **_kw: True)
    monkeypatch.setattr(scriptgen, "_replay_compiled_entry", lambda _cx, params, _s: {
        "answer": "$19.99", "error": None, "final_url": f"https://{site}/items/{params['item']}",
        "final_title": f"{params['item']} price",
        "final_text": f"{params['item']} price is $19.99",
        "full_text": f"{params['item']} price is $19.99",
        "page_excerpt": f"{params['item']} price is $19.99",
        "final_links": [], "evidence": [], "downloads": [], "run_s": 0.01,
        "requests": [["GET", f"https://{site}/items/{params['item']}", True, False]],
        "record_identity": {
            "schema": "atlas.record_identity/v1",
            "source_url": f"https://{site}/items/{params['item']}",
            "canonical_url": f"https://{site}/items/{params['item']}",
            "bindings": [{"param": "item", "value": params["item"], "kind": "url_path", "locator": params["item"]}],
        },
    })
    monkeypatch.setattr(scriptgen, "_verify", lambda *_a, **_kw: {"verdict": "pass", "answer_span": "$19.99"})
    monkeypatch.setattr(store, "compiled_binding_used", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        scriptgen, "execute",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("browser execute should not run on shape_http")),
    )

    out = scriptgen.solve_script(
        {"id": "t1", "site": site, "task": "Read price of beta", "start_url": f"https://{site}/items/beta",
         "task_kind": "extract_value", "forced_params": {"item": "beta"}},
        "gpt-6.1-sol",
        reuse=True,
        legacy=False,
        shape_id=shape_key,
    )
    assert out["ok_run"] is True and out["reuse"] == "shape_http"
    binding = store.get_verified_param_binding(
        site, shape_key, "", {"item": "beta"}, map_version=1,
        expected_code_sha256=scriptgen._file_sha(str(script_path)),
    )
    assert binding is not None
    assert binding["final_template"] == "item"
    assert binding["verifier_tightened"] is True
    ix = store.indexed_task(site, "Read price of beta", start_url=f"https://{site}/items/beta")
    assert ix is not None
    assert (ix["answer_sig"].get("fix") or {}).get("verify_always") is True


def test_record_identity_drops_stale_dom_proof_after_same_url_record_change(monkeypatch):
    from atlas import rt

    class _FakePage:
        def __init__(self):
            self.url = "https://app.test/record"
            self.dom = {"#card": "Record Alpha"}

        def on(self, *_a, **_kw):
            pass

        def off(self, *_a, **_kw):
            pass

        def remove_listener(self, *_a, **_kw):
            pass

        def set_default_timeout(self, *_a, **_kw):
            pass

        def set_default_navigation_timeout(self, *_a, **_kw):
            pass

        def evaluate(self, js, arg=None):
            if isinstance(arg, str) and arg in self.dom:
                return self.dom[arg]
            if isinstance(js, str) and "innerText" in js:
                return {"url": self.url, "title": "Record", "text": self.dom["#card"], "links": [], "attributes": []}
            return None

        def content(self):
            return f"<html><body><div id='card'>{self.dom['#card']}</div></body></html>"

        def title(self):
            return "Record"

        def is_closed(self):
            return False

    class _FakeCtx:
        def cookies(self):
            return []

        def route(self, *_a, **_kw):
            pass

        def expose_binding(self, *_a, **_kw):
            pass

        def expose_function(self, *_a, **_kw):
            pass

        def add_init_script(self, *_a, **_kw):
            pass

        def on(self, *_a, **_kw):
            pass

        def off(self, *_a, **_kw):
            pass

        def remove_listener(self, *_a, **_kw):
            pass

        def close(self):
            pass

    monkeypatch.setenv("ATLAS_BLOCK_MEDIA", "0")

    page = _FakePage()
    ctx = _FakeCtx()
    monkeypatch.setenv("ATLAS_PARAMS", '{"record": "Alpha"}')

    def run(p):
        rt.bind_record(p, "#card", record_key="Alpha",
                       bindings=[{"param": "record", "value": "Alpha", "kind": "dom_selector", "locator": "#card"}])
        # Mutate the same URL in place to a different record; stale Alpha proof must be dropped.
        p.dom["#card"] = "Record Beta"
        return "Beta"

    res = rt.run_in_browser(None, run, session_ctx=ctx, session_page=page, keep_open=True)
    assert res.get("record_identity") is None


def test_direct_document_leaf_skips_automap_and_reaches_writer(monkeypatch, tmp_path):
    events = []

    def forbidden_automap(site, start, **kw):
        raise AssertionError("automap must not crawl a direct document leaf")

    def fake_llm(model, system, user, **kw):
        if system == sg.WRITER:
            events.append("write")
            return {"json": {"shape": "read csv value", "params": {},
                             "code": "def run(page, params):\n"
                                     "    doc = download_url(page, 'https://x.test/data.csv', parse='csv')\n"
                                     "    return doc['records'][0]['Population']\n"},
                    "text": "{}", "usd": 0, "latency_s": 0}
        return {"json": {"verdict": "pass", "answer_span": "42"}, "text": "{}", "usd": 0, "latency_s": 0}

    start = "https://x.test/data.csv"
    monkeypatch.setattr(automap, "ensure_map", forbidden_automap)
    monkeypatch.setattr(sg, "OUT", tmp_path / "gen")
    monkeypatch.setattr(sg.llm, "call", fake_llm)
    monkeypatch.setattr(sg, "execute", lambda path, **kw: {
        "answer": "42", "error": None, "final_url": start, "final_text": "", "full_text": "",
        "final_links": [], "requests": [], "evidence": [], "run_s": 0.01,
        "downloads": [{"filename": "data.csv", "extension": "csv", "file_type": "csv",
                       "content_type": "text/csv", "size_bytes": 30, "sha256": "abc",
                       "url": start, "final_url": start, "direct": True,
                       "content_values": ["Name", "Population", "Alabama", "42"],
                       "content_lines": ["Name,Population", "Alabama,42"],
                       "headers": ["Name", "Population"], "row_count": 1}]})
    monkeypatch.setattr(sg.store, "get", lambda site, version=None: None)
    out = sg.solve_script({"id": "direct-doc", "site": "x.test", "start_url": start,
                           "task": "read the population"}, "model", reuse=False)
    assert out["automap"] == {"mapped": False, "skipped": "direct_document"}
    assert events == ["write"]
    assert out["verified"] is True, out["errors"]
