"""Warm-replay list completeness, trailing-slash start keys, and writer list guidance regressions."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from atlas import compiled, store  # noqa: E402
from atlas import scriptgen as sg  # noqa: E402


def test_answer_sig_records_nested_list_field_counts_and_recursive_shrink():
    answer = {"title": "Example", "authors": ["A", "B"], "meta": {"translators": ["C", "D"]}}
    sig = sg.answer_sig(answer)
    assert sig["list_field_counts"] == {"authors": 2, "meta.translators": 2}
    assert sig["fields"]["authors"]["count"] == 2

    shrunk = {"title": "Example", "authors": ["A"], "meta": {"translators": ["C", "D"]}}
    assert sg._exact_record_count_shrunk(sig, shrunk) is True
    shrunk_nested = {"title": "Example", "authors": ["A", "B"], "meta": {"translators": ["C"]}}
    assert sg._exact_record_count_shrunk(sig, shrunk_nested) is True
    unchanged = {"title": "Example", "authors": ["A", "B", "E"], "meta": {"translators": ["C", "D"]}}
    assert sg._exact_record_count_shrunk(sig, unchanged) is False


def test_answer_sig_records_per_row_nested_list_counts_and_shrink():
    rows = [{"release": "1.0", "libs": ["A", "B"]}, {"release": "2.0", "libs": ["C"]}]
    sig = sg.answer_sig(rows)
    assert sig["list_count_paths"] == [
        {"path": [0, "libs"], "count": 2},
        {"path": [1, "libs"], "count": 1},
    ]
    assert sig["list_field_counts"] == {"[0].libs": 2, "[1].libs": 1}
    shrunk_first = [{"release": "1.0", "libs": ["A"]}, {"release": "2.0", "libs": ["C"]}]
    shrunk_second = [{"release": "1.0", "libs": ["A", "B"]}, {"release": "2.0", "libs": []}]
    unchanged = [{"release": "1.0", "libs": ["A", "B", "D"]}, {"release": "2.0", "libs": ["C"]}]
    assert sg._exact_record_count_shrunk(sig, shrunk_first) is True
    assert sg._exact_record_count_shrunk(sig, shrunk_second) is True
    assert sg._exact_record_count_shrunk(sig, unchanged) is False


def test_answer_contract_sig_records_page_baseline_and_observed_redirects():
    rows = [{"title": "Alpha"}, {"title": "Beta"}]
    res = {
        "answer": rows,
        "final_text": "Alpha\nBeta",
        "full_text": "Alpha\nBeta",
        "final_links": [("Alpha", "https://e.test/a"), ("Beta", "https://e.test/b")],
        "document_responses": [
            {"url": "https://e.test/docs", "status": 301},
            {"url": "https://e.test/docs/", "status": 200,
             "redirect_chain": ["https://e.test/docs", "https://e.test/docs/"]},
        ],
    }
    sig = sg.answer_contract_sig(sg.answer_sig(rows), res)
    assert sig["_page_line_count"] == 2
    assert sig["_page_link_count"] == 2
    assert sig["_observed_redirects_v2"] == [["https://e.test/docs", "https://e.test/docs/"]]


def test_answer_contract_sig_records_page_baseline_for_dict_nested_list():
    res = {"answer": {"authors": ["Alice", "Bob"]}, "final_text": "Authors\nAlice\nBob",
           "full_text": "Authors\nAlice\nBob", "final_links": [("Alice", "https://e.test/a")]}
    sig = sg.answer_contract_sig(sg.answer_sig(res["answer"]), res)
    assert sig["_page_line_count"] == 3
    assert sig["_page_link_count"] == 1


def test_adjacent_rows_do_not_prove_trailing_slash_redirect_when_redirect_points_elsewhere():
    bare, slash, other = "https://e.test/docs", "https://e.test/docs/", "https://e.test/other"
    res = {
        "answer": {"authors": ["Alice", "Bob"]},
        "final_text": "Authors\nAlice\nBob",
        "full_text": "Authors\nAlice\nBob",
        "document_responses": [
            {"url": bare, "status": 302, "redirect_chain": [bare, other]},
            {"url": slash, "status": 200},
        ],
    }
    sig = sg.answer_contract_sig(sg.answer_sig(res["answer"]), res)
    pairs = sig.get("_observed_redirects_v2") or []
    assert [bare, other] in pairs
    assert [bare, slash] not in pairs
    assert sg._start_url_matches_verified(bare, slash, sig) is False


def test_redirected_from_parentage_proves_trailing_slash_redirect():
    bare, slash = "https://e.test/docs", "https://e.test/docs/"
    res = {"answer": "ok", "final_text": "ok",
           "document_responses": [{"url": slash, "status": 200, "redirected_from": bare}]}
    assert sg._observed_redirect_pairs(res) == [[bare, slash]]


def test_records_page_growth_checks_lines_and_links_without_answer_growth():
    sig = {"records": True, "count": 2, "_page_line_count": 2, "_page_link_count": 2}
    res = {"answer": [{"title": "Alpha"}, {"title": "Beta"}],
           "final_text": "Alpha\nBeta\nGamma", "full_text": "Alpha\nBeta\nGamma",
           "final_links": [("a", "u"), ("b", "u")]}
    assert sg._records_page_grew_without_answer(sig, res) is True
    res["final_text"] = res["full_text"] = "Alpha\nBeta"
    res["final_links"] = [("a", "u"), ("b", "u"), ("c", "u")]
    assert sg._records_page_grew_without_answer(sig, res) is True
    res["final_links"] = [("a", "u"), ("b", "u")]
    assert sg._records_page_grew_without_answer(sig, res) is False
    res["answer"] = [{"title": "Alpha"}, {"title": "Beta"}, {"title": "Gamma"}]
    res["final_text"] = res["full_text"] = "Alpha\nBeta\nGamma"
    assert sg._records_page_grew_without_answer(sig, res) is False


def test_trailing_slash_start_equivalence_requires_observed_3xx_redirect():
    bare, slash = "https://e.test/docs", "https://e.test/docs/"
    assert sg._start_url_matches_verified(bare, bare, {})
    assert not sg._start_url_matches_verified(bare, slash, {})
    sig = {"_observed_redirects_v2": [[bare, slash]]}
    assert sg._start_url_matches_verified(bare, slash, sig)
    assert sg._start_url_matches_verified(slash, bare, sig)
    assert not sg._start_url_matches_verified("https://e.test/other", slash, sig)


def _exact_world(monkeypatch, tmp_path, verified_answer, verified_text, replay_answer, replay_text,
                 *, task_kind="extract_value", verified_links=None, replay_links=None,
                 start_path="/items", task_start=None, sig_extra=None, output_schema=None):
    monkeypatch.setenv("ATLAS_HTTP", "0")
    monkeypatch.setenv("ATLAS_PATCH", "0")
    monkeypatch.setenv("ATLAS_INTENT", "0")
    monkeypatch.setattr(store, "DB", tmp_path / "store.db")
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setattr(store, "SCRIPT_CACHE", tmp_path / "script-cache")
    monkeypatch.setattr(sg, "OUT", tmp_path / "generated")
    site = "warm.test"
    start = f"https://{site}{start_path}"
    run_start = task_start or start
    m = {"site": site, "base_url": f"https://{site}/", "version": 1, "templates": [], "connectors": [],
         "site_actions": [], "pages": [], "links": []}
    monkeypatch.setattr(store, "get", lambda s, v=None: m if s == site else None)
    c = store.conn()
    c.execute("INSERT INTO active VALUES (?, 1, 'now', 'test')", (site,))
    c.commit()

    script = tmp_path / "shape.py"
    script.write_text("# --- end helpers ---\ndef run(page, params):\n    return None\n_OBS_JS = 'x'",
                      encoding="utf-8")
    verified_res = {"answer": verified_answer, "final_text": verified_text, "full_text": verified_text,
                    "final_links": verified_links or []}
    sig = {**sg.answer_contract_sig({**sg.answer_sig(verified_answer),
                                     "fix": sg.answer_fix(verified_answer, verified_answer)}, verified_res),
           "_start_url": start, "_final_url": start}
    if sig_extra:
        sig.update(sig_extra)
    task_text = "List the item details." if task_kind == "extract_records" else "Who wrote the item?"
    key = store.save_shape(site, "item details", None, {}, str(script), sig, task_text)
    assert key
    spec_task = {"task": task_text, "task_kind": task_kind}
    if output_schema:
        spec_task["output_schema"] = output_schema
    contract_key = sg.contract.output_contract_key(sg.contract.StepSpec.from_task(spec_task))
    assert store.index_task(site, task_text, key, {}, sig, contract_key=contract_key, start_url=start) is True

    def fake_execute(path, **kwargs):
        return {"answer": replay_answer, "error": None, "final_url": run_start, "final_title": "Items",
                "final_text": replay_text, "full_text": replay_text, "final_links": replay_links or [],
                "requests": [], "evidence": [], "downloads": [], "run_s": 0.01}

    calls = []

    def fake_llm(model, system, user, **kwargs):
        if system is sg.VERIFIER:
            calls.append("verify")
            return {"json": {"verdict": "pass", "answer_span": "", "reason": "grounded", "next": ""},
                    "text": "", "usd": 0.001, "latency_s": 0.01}
        raise AssertionError(f"unexpected model call: {system!r}")

    monkeypatch.setattr(sg, "execute", fake_execute)
    monkeypatch.setattr(sg.llm, "call", fake_llm)
    task = {"id": "warm", "site": site, "start_url": run_start, "task": task_text, "task_kind": task_kind}
    if output_schema:
        task["output_schema"] = output_schema
    return sg.solve_script(task, "model", reuse=True, legacy=False), calls


def _allow_libs_list_type(monkeypatch):
    real_schema_field_types = sg.contract.schema_field_types
    real_validate_schema_types = sg.contract.validate_schema_types

    def has_libs_list(schema):
        field_types = schema.get("field_types") if isinstance(schema, dict) else None
        return isinstance(field_types, dict) and field_types.get("libs") in {"list", "array"}

    def patched_types(schema):
        out = real_schema_field_types(schema)
        if has_libs_list(schema):
            out["libs"] = schema["field_types"]["libs"]
        return out

    def patched_validate(answer, schema):
        if has_libs_list(schema):
            return None
        return real_validate_schema_types(answer, schema)

    monkeypatch.setattr(sg.contract, "schema_field_types", patched_types)
    monkeypatch.setattr(sg.contract, "validate_schema_types", patched_validate)
    return {"fields": ["release", "libs"], "field_types": {"libs": "list"}}


def test_exact_nested_list_shrink_forces_verifier(monkeypatch, tmp_path):
    verified = {"authors": ["Alice", "Bob"]}
    replay = {"authors": ["Alice"]}
    text = "Authors\nAlice\nBob"
    out, calls = _exact_world(monkeypatch, tmp_path, verified, text, replay, text)
    assert out["verified"] is True and out["reuse"] == "exact"
    assert calls == ["verify"] and out["llm_calls"] == 1


def test_exact_nested_list_unchanged_stays_zero_llm(monkeypatch, tmp_path):
    answer = {"authors": ["Alice", "Bob"]}
    text = "Authors\nAlice\nBob"
    out, calls = _exact_world(monkeypatch, tmp_path, answer, text, dict(answer), text)
    assert out["verified"] is True and out["reuse"] == "exact"
    assert calls == [] and out["llm_calls"] == 0


def test_exact_nested_list_page_growth_forces_verifier(monkeypatch, tmp_path):
    answer = {"authors": ["Alice", "Bob"]}
    verified_text = "Authors\nAlice\nBob"
    grown_text = "Authors\nAlice\nBob\nCarol"
    out, calls = _exact_world(monkeypatch, tmp_path, answer, verified_text, dict(answer), grown_text)
    assert out["verified"] is True and out["reuse"] == "exact"
    assert calls == ["verify"] and out["llm_calls"] == 1


def test_exact_record_row_nested_list_shrink_forces_verifier(monkeypatch, tmp_path):
    schema = _allow_libs_list_type(monkeypatch)
    verified = [{"release": "1.0", "libs": ["A", "B"]}]
    replay = [{"release": "1.0", "libs": ["A"]}]
    text = "release 1.0\nA\nB"
    out, calls = _exact_world(monkeypatch, tmp_path, verified, text, replay, text,
                              task_kind="extract_records", output_schema=schema)
    assert out["verified"] is True and out["reuse"] == "exact"
    assert calls == ["verify"] and out["llm_calls"] == 1


def test_exact_record_row_nested_list_page_growth_forces_verifier(monkeypatch, tmp_path):
    schema = _allow_libs_list_type(monkeypatch)
    rows = [{"release": "1.0", "libs": ["A", "B"]}]
    verified_text = "release 1.0\nA\nB"
    grown_text = "release 1.0\nA\nB\nrelease 2.0\nC"
    replay = [dict(row, libs=list(row["libs"])) for row in rows]
    out, calls = _exact_world(monkeypatch, tmp_path, rows, verified_text, replay, grown_text,
                              task_kind="extract_records", output_schema=schema)
    assert out["verified"] is True and out["reuse"] == "exact"
    assert calls == ["verify"] and out["llm_calls"] == 1


def test_exact_records_page_growth_without_answer_growth_forces_verifier(monkeypatch, tmp_path):
    rows = [{"title": "Alpha"}, {"title": "Beta"}]
    verified_text = "Alpha\nBeta"
    grown_text = "Alpha\nBeta\nGamma"
    out, calls = _exact_world(monkeypatch, tmp_path, rows, verified_text, rows, grown_text,
                              task_kind="extract_records")
    assert out["verified"] is True and out["reuse"] == "exact"
    assert calls == ["verify"] and out["llm_calls"] == 1


def test_exact_records_unchanged_page_stays_zero_llm(monkeypatch, tmp_path):
    rows = [{"title": "Alpha"}, {"title": "Beta"}]
    text = "Alpha\nBeta"
    out, calls = _exact_world(monkeypatch, tmp_path, rows, text, [dict(r) for r in rows], text,
                              task_kind="extract_records")
    assert out["verified"] is True and out["reuse"] == "exact"
    assert calls == [] and out["llm_calls"] == 0


def test_exact_replay_uses_redirect_proven_trailing_slash_variant(monkeypatch, tmp_path):
    answer = {"authors": ["Alice", "Bob"]}
    text = "Authors\nAlice\nBob"
    host = "https://warm.test"
    bare, slash = host + "/docs", host + "/docs/"
    out, calls = _exact_world(monkeypatch, tmp_path, answer, text, dict(answer), text,
                              start_path="/docs", task_start=slash,
                              sig_extra={"_observed_redirects_v2": [[bare, slash]]})
    assert out["verified"] is True and out["reuse"] == "exact"
    assert calls == [] and out["llm_calls"] == 0


def test_http_replay_nested_list_shrink_is_refused_for_browser_verification(monkeypatch):
    sig = sg.answer_sig({"authors": ["Alice", "Bob"]})
    ix = {"key": "shape", "params": {}, "answer_sig": sig, "shape_code_sha": "sha", "shape_map_version": None}
    monkeypatch.setattr(store, "compiled_for", lambda *a, **k: {"uses": 0})
    monkeypatch.setattr(compiled, "replay", lambda cx: {
        "answer": {"authors": ["Alice"]}, "error": None, "final_url": "https://warm.test/items",
        "final_text": "Authors\nAlice\nBob", "full_text": "Authors\nAlice\nBob", "final_links": [],
        "requests": [], "evidence": [], "downloads": [], "run_s": 0.01})
    out = {"errors": []}
    got = sg._http_replay({"task": "Who wrote the item?", "start_url": "https://warm.test/items"},
                          "warm.test", None, ix, out, lambda *a: None)
    assert got is None
    assert any("list count shrank" in e for e in out["errors"])


def test_verified_param_binding_nested_list_shrink_falls_back_to_verifier(monkeypatch, tmp_path):
    monkeypatch.setenv("ATLAS_HTTP", "0")
    monkeypatch.setenv("ATLAS_PATCH", "0")
    monkeypatch.setenv("ATLAS_INTENT", "0")
    monkeypatch.setattr(store, "DB", tmp_path / "store.db")
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setattr(store, "SCRIPT_CACHE", tmp_path / "script-cache")
    monkeypatch.setattr(sg, "OUT", tmp_path / "generated")
    site = "verified-warm.test"
    start = f"https://{site}/"
    final_url = f"{start}category/Science"
    version = store.save(site, {"schema": "atlas/0.1", "site": site, "base_url": start,
                                "created_at": store.now(), "templates": [], "connectors": [], "site_actions": [],
                                "pages": [], "links": []}, None, [], 0.0)
    store.activate(site, version, reason="test")
    monkeypatch.setattr(sg, "final_template", lambda m, url: "category")
    script = tmp_path / "shape.py"
    script.write_text("def run(page, params):\n    return {}\n", encoding="utf-8")
    donor_answer = {"authors": ["Mary", "Nina"]}
    donor_sig = {**sg.answer_sig(donor_answer), "_start_url": start, "_final_url": f"{start}category/Mystery"}
    key = store.save_shape(site, "authors of {category} books", "category", {"category": "Mystery"}, str(script),
                           donor_sig, "authors of Mystery books")
    assert key

    binding_answer = {"authors": ["Alice", "Bob"]}
    binding_text = "Science authors\nAlice\nBob"
    binding_res = {"answer": binding_answer, "final_url": final_url, "final_title": "Science",
                   "final_text": binding_text, "full_text": binding_text, "final_links": []}
    binding_sig = {**sg.answer_contract_sig(sg.answer_sig(binding_answer), binding_res),
                   "_start_url": start, "_final_url": final_url}
    identity = sg._build_record_identity(binding_res, {"category": "Science"})
    assert store.save_verified_param_binding(site, key, "", {"category": "Science"}, binding_sig, "category",
                                             version, record_identity=identity)

    def fake_execute(path, **kwargs):
        return {"answer": {"authors": ["Alice"]}, "error": None, "final_url": final_url, "final_title": "Science",
                "final_text": binding_text, "full_text": binding_text, "final_links": [], "requests": [],
                "evidence": [], "downloads": [], "run_s": 0.01}

    calls = []

    def fake_llm(model, system, user, **kwargs):
        if system is sg.VERIFIER:
            calls.append("verify")
            return {"json": {"verdict": "pass", "answer_span": "", "reason": "grounded", "next": ""},
                    "text": "", "usd": 0.001, "latency_s": 0.01}
        raise AssertionError(f"unexpected model call: {system!r}")

    monkeypatch.setattr(sg, "execute", fake_execute)
    monkeypatch.setattr(sg.llm, "call", fake_llm)
    task = {"id": "vp", "site": site, "start_url": start, "task": "authors of science books",
            "task_kind": "extract_value", "forced_params": {"category": "Science"}}
    out = sg.solve_script(task, "model", reuse=True, legacy=False, shape_id=key)
    assert out["verified"] is True and out["reuse"] == "shape"
    assert calls == ["verify"] and out["llm_calls"] == 1


def test_writer_prompt_requires_top_level_list_items_only():
    assert "collect ONLY direct top-level `li` elements" in sg.WRITER
    assert "never `querySelectorAll('li')`" in sg.WRITER
    assert "boost" not in sg.WRITER.lower()


def test_writer_prompt_covers_directory_rows_arrays_and_compact_cold_code():
    assert "`Parent Directory`" in sg.WRITER
    assert "never drop `15:13` from `2018-12-30 15:13`" in sg.WRITER
    assert '`field_types[k] == "list"`' in sg.WRITER
    assert "even when there is only 1 item" in sg.WRITER
    assert "never return a bare string" in sg.WRITER
    assert "8–18 lines" in sg.WRITER
    assert "no comments, no docstrings, no debug header/row-count payloads" in sg.WRITER
    assert 'keep `"reasoning": ""`' in sg.WRITER
