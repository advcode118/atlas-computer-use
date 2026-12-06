"""Offline regression tests for record identity, focused verification, and verified-param reuse."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from atlas import automap, rt, store  # noqa: E402
from atlas import scriptgen as sg  # noqa: E402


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
    base = {"site": "x.test", "start_url": "https://x.test/", "task_kind": "extract_value"}
    first = sg.solve_script({**base, "id": "one", "task": "count science books",
                             "forced_params": {"category": "Science"}}, "model",
                            reuse=True, legacy=False, shape_id=key)
    assert first["verified"] is True and first["reuse"] == "shape" and len(calls) == 1
    binding = store.get_verified_param_binding("x.test", key, "", {"category": "Science"})
    assert binding and binding["verifier_tightened"] is False

    calls.clear()
    second = sg.solve_script({**base, "id": "two", "task": "total science books",
                              "forced_params": {"category": "Science"}}, "model",
                             reuse=True, legacy=False, shape_id=key)
    assert second["verified"] is True and second["reuse"] == "verified_params"
    assert second["llm_calls"] == 0 and calls == []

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
        return {"cost": 0.0}

    _m, info = automap.ensure_map("static-bootstrap.test", "https://static-bootstrap.test/start",
                                  mapper=fake_mapper, log=lambda *a: None)
    assert info["fast_bootstrap"] == "single_page_http"
    assert info["readonly_audit_clean"] is True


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
