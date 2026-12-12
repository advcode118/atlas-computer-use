"""Regression tests covering Astra Round-4 findings and Wave-3 live fixes."""

from __future__ import annotations

import ast
from concurrent.futures import Future

import pytest

from atlas import contract, providers, runtime, scriptgen
from atlas.compass import compute, engine, safety


def test_astra_r4_1_container_null_dict_and_list_rejected():
    eng = engine.CompassEngine()
    eng.values["calc_dict"] = {"status": "ok", "output": {"release_date": None}, "provenance": {"release_date": "G"}}
    eng.values["calc_list"] = {"status": "ok", "output": [None], "provenance": ["G"]}
    kind_d, _ = eng._provenance_detail("@calc_dict.output")
    kind_l, _ = eng._provenance_detail("@calc_list.output")
    assert kind_d == "unsupported"
    assert kind_l == "unsupported"


def test_astra_r4_2_order_furniture_table_is_external_commit():
    assert safety.classify_effect("Order a table from the furniture store", "read_only") == "external_commit"
    assert safety.classify_effect("Order the flowers by size for delivery tomorrow", "read_only") == "external_commit"
    assert safety.classify_effect("Order the list of products alphabetically", "read_only") == "read_only"
    assert safety.classify_effect("Order the table of products by price descending", "read_only") == "read_only"


def test_astra_r4_3_ifexp_rejects_same_origin_and_compound_tautology_allows_interval_choices():
    s1_goal = "identify which interval was longer ('1.2.3_to_1.2.8' or '1.2.8_to_1.2.11')"
    m5_goal = "identify the longest consecutive interval ('3.5.0_to_3.6.0', '3.6.0_to_3.7.0', or '3.7.0_to_3.8.0')"
    ev_s1 = engine._CompassProvenanceEvaluator(
        {"d1": "G", "d2": "G"}, {"d1": 100, "d2": 200},
        goal_text=s1_goal, input_origins={"d1": {"leaf.a"}, "d2": {"leaf.b"}},
    )
    assert ev_s1._ifexp_shape(ast.parse("'1.2.3_to_1.2.8' if d1 >= d2 else '1.2.8_to_1.2.11'", mode="eval").body) == "G"

    ev_m5 = engine._CompassProvenanceEvaluator(
        {"a": "G", "b": "G", "c": "G"}, {"a": 10, "b": 30, "c": 20},
        goal_text=m5_goal, input_origins={"a": {"leaf.a"}, "b": {"leaf.b"}, "c": {"leaf.c"}},
    )
    assert ev_m5._ifexp_shape(
        ast.parse("'3.5.0_to_3.6.0' if a >= b and a >= c else ('3.6.0_to_3.7.0' if b >= c else '3.7.0_to_3.8.0')", mode="eval").body
    ) == "G"

    ev_bad = engine._CompassProvenanceEvaluator(
        {"d": "G", "e": "G"}, {"d": "2024-01-01", "e": "2024-01-01"},
        goal_text=s1_goal, input_origins={"d": {"leaf.date"}, "e": {"leaf.date"}},
    )
    assert ev_bad._ifexp_shape(ast.parse("'1.2.3_to_1.2.8' if d == e else '1.2.8_to_1.2.11'", mode="eval").body) != "G"
    assert ev_bad._ifexp_shape(ast.parse("'1.2.3_to_1.2.8' if (d == d) and (d == d) else '1.2.8_to_1.2.11'", mode="eval").body) != "G"


def test_astra_r4_4_same_line_list_growth_and_legacy_signature_require_verify():
    r1 = {"answer": {"authors": ["Alice", "Bob"]}, "final_text": "Authors: Alice, Bob", "final_links": []}
    sig = scriptgen.answer_contract_sig(scriptgen.answer_sig(r1["answer"]), r1)
    r2 = {"answer": {"authors": ["Alice", "Bob"]}, "final_text": "Authors: Alice, Bob, Carol", "final_links": []}
    assert scriptgen._warm_list_completeness_risk(sig, r2) is not None
    legacy_sig = {k: v for k, v in sig.items() if k != "_page_text_sha256"}
    assert scriptgen._warm_list_completeness_risk(legacy_sig, r1) is not None
    assert scriptgen._warm_list_completeness_risk(sig, r1) is None


def test_astra_r4_5_legacy_unversioned_redirects_not_trusted():
    old_sig = {"_observed_redirects": [["https://example.test/docs", "https://example.test/docs/"]]}
    assert not scriptgen._redirect_proves_start_equivalence(old_sig, "https://example.test/docs", "https://example.test/docs/")
    new_sig = {"_observed_redirects_v2": [["https://example.test/docs", "https://example.test/docs/"]]}
    assert scriptgen._redirect_proves_start_equivalence(new_sig, "https://example.test/docs", "https://example.test/docs/")


def test_astra_r4_6_http_205_is_not_committed_document_status():
    assert not runtime._committed_document_status(205)
    assert not contract._committed_document_status(205)
    assert not runtime._committed_document_status(204)
    assert not contract._committed_document_status(204)


def test_astra_r4_7_last_run_operator_allowed_hosts_cannot_widen_spec():
    step = contract.StepSpec(id="s1", site="example.com", task="read", operator_allowed_hosts=("example.com",))
    scope, exact = contract._scoped_navigation_hosts(
        step, step, {"last_run": {"operator_allowed_hosts": ["www.example.com"]}}, {}, "example.com"
    )
    groups = scope["operator_groups"]
    assert len(groups) == 2
    assert not all(contract._navigation_host_in_scope("https://www.example.com/", g, exact_hosts=exact) for g in groups)


def test_astra_r4_8_comma_on_host_splits_absence_clauses():
    spans = engine.CompassEngine._goal_clause_spans("On alpha.test, check x.tar.gz, on beta.test, check x.tar.gz")
    assert len(spans) == 2


def test_astra_r4_9_prewarm_outliving_overlap_stays_reported_in_cleanup(monkeypatch):
    monkeypatch.setattr(runtime, "wait_prewarm", lambda timeout=2.0: False)
    eng = engine.CompassEngine()
    eng._prewarm_started = True
    fut = Future()
    fut.set_result(None)
    eng._join_turn1_automap_overlap([fut])
    assert eng._prewarm_started is True
    unjoined = eng._cleanup_execution_state(None)
    assert unjoined >= 1


def test_astra_r4_10_source_line_attachment_respects_48k_cap():
    eng = engine.CompassEngine()
    needle = "perl-5.36.0.tar.gz 28-May-2022 10:00 19M"
    raw = ("padding line\n" * 4200) + needle + "\n"
    pub = {"page_text_excerpt": raw[:48000], "page_excerpt": raw[:48000], "evidence": {"page_excerpt": raw[:48000]}}
    eng._raw_final_texts[id(pub)] = raw
    eng._cited_leaf_evidence = lambda s: [({"id": "r"}, pub)]
    eng._attach_final_answer_source_lines(type("A", (), {"sources": ["r"]})(), {"t": "perl-5.36.0.tar.gz"})
    assert needle in pub["page_excerpt"]
    assert len(pub["page_excerpt"]) <= 48000


def test_astra_r4_13_typed_modelspec_gets_adaptive_low_single_attempt():
    spec_m = providers.ModelSpec("openai", "gpt-6.1-sol", "medium")
    calls = []

    def fake_complete(model, system, prompt, json_schema=None, timeout_s=180, max_attempts=None):
        calls.append((model, max_attempts))
        return {"json": {"actions": [{"type": "abstain", "id": "a", "result": None}]}, "text": "", "attempts": 1}

    eng = engine.CompassEngine(compass_model=spec_m, complete=fake_complete)
    res = eng.run("Read https://example.test/")
    assert res.status == "abstained"
    assert isinstance(calls[0][0], providers.ModelSpec)
    assert calls[0][0].effort == "low"
    assert calls[0][1] == 1


def test_astra_r4_s5_and_m4_grounding_fixes():
    ok_cross, _ = contract._value_grounding_in_pages(
        "guide.pdf",
        contract._build_evidence_pages(
            "archive listing", [("guide.pdf", "https://elsewhere.test/private/guide.pdf")],
            "", "https://docs.test/archive/", None, None, None, False,
        ),
        set(), set(), "url_field", [], None,
    )
    assert not ok_cross
    ok_sign, _ = contract._value_grounding_in_pages(
        "busybox-0.60.3.tar.bz2.sign",
        contract._build_evidence_pages(
            "busybox-0.60.3.tar.bz2..>",
            [("busybox-0.60.3.tar.bz2..>", "https://busybox.net/downloads/busybox-0.60.3.tar.bz2.sign")],
            "", "https://busybox.net/downloads/", None, None, None, False,
        ),
        set(), set(), "file_name", [], None,
    )
    assert ok_sign
    assert contract.validate_records_grounding(
        [{"libs": ["Alice", "Bob"]}], "Alice and Bob",
        schema={"field_types": {"libs": "list"}}, page_url="https://example.test/",
    ) is None


def test_astra_r4_focused_excerpt_long_line_and_compute_size_bytes():
    long_line = ("a" * 5000) + " geos-3.11.0.tar.bz2 2022-07-01 4.5M " + ("b" * 5000)
    ex = scriptgen._focused_verify_excerpt(long_line, [{"filename": "geos-3.11.0.tar.bz2"}], {"task": "read geos"}, max_chars=8000)
    assert "geos-3.11.0.tar.bz2" in ex and len(ex) <= 8000
    assert compute.size_bytes("2.3 MiB") == pytest.approx(2.3 * 1024 * 1024)
    assert compute.size_bytes("4.1M") == pytest.approx(4.1 * 1024 * 1024)
    assert compute.size_bytes("512K") == pytest.approx(512 * 1024)


def test_astra_r5_all_9_counterexamples():
    # 1. Critical #1: nested list with single "G" shape containing None must be rejected
    eng = engine.CompassEngine()
    eng.values["calc"] = {
        "status": "ok",
        "output": {"found": False, "release_date": None, "other": [None]},
        "provenance": {"found": "G", "release_date": "absence_null", "other": "G"},
    }
    eng._literal_absence_allowed = lambda path, sources: path == "$.release_date"
    assert not eng._reference_absence_null_container_valid("@calc.output", {"leaf"})

    # 2. High #2: "Order the coffee table from IKEA" is external_commit
    assert safety.classify_effect("Order the coffee table from IKEA", "read_only") == "external_commit"
    assert safety.classify_effect("Order the table of products", "read_only") == "read_only"

    # 3. High #3: identical multi-endpoint origin sets on d == e must not ground
    s1_goal = "identify which interval was longer ('1.2.3_to_1.2.8' or '1.2.8_to_1.2.11')"
    ev = engine._CompassProvenanceEvaluator(
        {"d": "G", "e": "G"}, {"d": 100, "e": 100},
        goal_text=s1_goal, input_origins={"d": {"leaf.d1", "leaf.d2"}, "e": {"leaf.d1", "leaf.d2"}},
    )
    assert ev._ifexp_shape(ast.parse("'1.2.3_to_1.2.8' if d == e else '1.2.8_to_1.2.11'", mode="eval").body) != "G"

    # 4. High #7: last_run.visited_urls cannot leak beta.test/old past alpha.test operator scope
    step = contract.StepSpec(id="s1", site="alpha.test", task="read", operator_allowed_hosts=("alpha.test",))
    rec = contract.receipt_from_solve(
        step,
        {
            "answer": "ok",
            "verified": True,
            "last_run": {
                "final_url": "https://alpha.test/page",
                "final_text": "ok",
                "visited_urls": ["https://beta.test/old", "https://alpha.test/page"],
            },
        },
    )
    assert "https://beta.test/old" not in (rec.evidence.get("visited_urls") or [])

    # 5. Medium #10: capping at 48K preserves another final-answer scalar in the trimmed tail
    eng10 = engine.CompassEngine()
    early_scalar = "perl-5.28.0.tar.gz"
    late_scalar = "perl-5.36.0.tar.gz"
    base = ("x" * 47950) + "\n" + early_scalar + "\n"
    raw = base + ("y" * 5000) + "\n" + late_scalar + "\n"
    pub = {"page_text_excerpt": base[:48000], "page_excerpt": base[:48000], "evidence": {"page_excerpt": base[:48000]}}
    eng10._raw_final_texts[id(pub)] = raw
    eng10._cited_leaf_evidence = lambda s: [({"id": "r"}, pub)]
    eng10._attach_final_answer_source_lines(type("A", (), {"sources": ["r"]})(), {"a": early_scalar, "b": late_scalar})
    assert len(pub["page_excerpt"]) <= 48000
    assert early_scalar in pub["page_excerpt"] and late_scalar in pub["page_excerpt"]

    # 6. Medium focused excerpt: two records on long lines both appear in excerpt
    line1 = ("a" * 4000) + " rec-one.tar.gz " + ("a" * 4000)
    line2 = ("b" * 4000) + " rec-two.tar.gz " + ("b" * 4000)
    ex = scriptgen._focused_verify_excerpt(
        line1 + "\n" + line2,
        [{"filename": "rec-one.tar.gz"}, {"filename": "rec-two.tar.gz"}],
        {"task": "read"}, max_chars=8000,
    )
    assert "rec-one.tar.gz" in ex and "rec-two.tar.gz" in ex and len(ex) <= 8000

    # 7. S5: absolute href without page URL cannot ground filename basename
    ok_no_origin, _ = contract._value_grounding_in_pages(
        "busybox-1.0.tar.bz2.sign",
        contract._build_evidence_pages(
            "listing", [("busybox..>", "https://evil.test/busybox-1.0.tar.bz2.sign")],
            "", "", None, None, None, False,
        ),
        set(), set(), "file_name", [], None,
    )
    assert not ok_no_origin

    # 8. size_bytes preserves exact int precision above 2**53
    a = compute.size_bytes("9,007,199,254,740,993")
    b = compute.size_bytes("9,007,199,254,740,992")
    assert isinstance(a, int) and isinstance(b, int) and a != b


def test_astra_r6_all_8_counterexamples():
    # 1. High #1: planner-supplied empty list with provenance "C" rejected alongside valid absence null
    eng = engine.CompassEngine()
    eng.values["calc"] = {
        "status": "ok",
        "output": {"found": False, "release_date": None, "other": []},
        "provenance": {"found": "G", "release_date": "absence_null", "other": "C"},
    }
    eng._literal_absence_allowed = lambda path, sources: path == "$.release_date"
    assert not eng._reference_absence_null_container_valid("@calc.output", {"leaf"})

    # 2. High #2: plural coffee tables on website is external_commit
    assert safety.classify_effect("Order the coffee tables on the IKEA website", "read_only") == "external_commit"
    assert safety.classify_effect("Order the list of products alphabetically", "read_only") == "read_only"

    # 3. High #3: non-comparison arithmetic guard `not (d - e)` rejected
    s1_goal = "identify which interval was longer ('1.2.3_to_1.2.8' or '1.2.8_to_1.2.11')"
    ev = engine._CompassProvenanceEvaluator(
        {"d": "G", "e": "G"}, {"d": 100, "e": 100},
        goal_text=s1_goal, input_origins={"d": {"leaf.d1", "leaf.d2"}, "e": {"leaf.d1", "leaf.d2"}},
    )
    assert ev._ifexp_shape(ast.parse("'1.2.3_to_1.2.8' if not (d - e) else '1.2.8_to_1.2.11'", mode="eval").body) != "G"

    # 4. High #7: off-envelope visited_urls fails receipt and records violation signal
    step = contract.StepSpec(id="s1", site="alpha.test", task="read", operator_allowed_hosts=("alpha.test",))
    rec = contract.receipt_from_solve(
        step,
        {
            "answer": "ok",
            "verified": True,
            "last_run": {
                "final_url": "https://alpha.test/page",
                "final_text": "ok",
                "visited_urls": ["https://beta.test/old", "https://alpha.test/page"],
            },
        },
    )
    assert rec.status == "failed" and rec.verified is False
    assert "https://beta.test/old" not in (rec.evidence.get("visited_urls") or [])
    assert "https://beta.test/old" in (rec.evidence.get("operator_scope_violation_urls") or [])

    # 5. #10: scalar straddling the 48K cut is still rescued
    eng10 = engine.CompassEngine()
    straddle = "perl-5.28.0.tar.gz"
    late = "perl-5.36.0.tar.gz"
    base = ("x" * 47965) + straddle + ("x" * 50)
    raw = base + ("y" * 5000) + "\n" + late + "\n"
    pub = {"page_text_excerpt": base[:48000], "page_excerpt": base[:48000], "evidence": {"page_excerpt": base[:48000]}}
    eng10._raw_final_texts[id(pub)] = raw
    eng10._cited_leaf_evidence = lambda s: [({"id": "r"}, pub)]
    eng10._attach_final_answer_source_lines(type("A", (), {"sources": ["r"]})(), {"a": straddle, "b": late})
    assert len(pub["page_excerpt"]) <= 48000
    assert straddle in pub["page_excerpt"] and late in pub["page_excerpt"]

    # 6. Focused excerpt: 6 short IDs with first 2 on same line all survive (>10KB input vs 8KB cap)
    ids = [f"pkg-0.{i}.0.tar.gz" for i in range(6)]
    doc = f"{ids[0]} {ids[1]}\n" + "\n".join(f"{'z' * 2500}\n{tok}" for tok in ids[2:])
    assert len(doc) > 10000
    ex = scriptgen._focused_verify_excerpt(doc, [{"filename": tok} for tok in ids], {"task": "read"}, max_chars=8000)
    assert all(tok in ex for tok in ids) and len(ex) <= 8000

    # 7. S5: protocol-relative //beta.test/files/test.sign rejected when page_origin is missing
    ok_proto, _ = contract._value_grounding_in_pages(
        "test.sign",
        contract._build_evidence_pages(
            "listing", [("test..>", "//beta.test/files/test.sign")],
            "", "", None, None, None, False,
        ),
        set(), set(), "file_name", [], None,
    )
    assert not ok_proto

    # 8. Verifier prompt preserves structured absence requirement on empty lists
    assert "non-empty JSON list" in scriptgen.VERIFIER and "empty lists still require" in scriptgen.VERIFIER


def test_astra_r7_all_4_principled_fixes():
    from atlas.compass.models import receipt_public_dict

    # 1. High #7: 49 allowed visits + 1 off-scope visit + allowed final_url fails AND public dict triggers Compass discard
    step = contract.StepSpec(id="s1", site="alpha.test", task="read", operator_allowed_hosts=("alpha.test",))
    visited = [f"https://alpha.test/p{i}" for i in range(49)] + ["https://beta.test/secret", "https://alpha.test/final"]
    rec = contract.receipt_from_solve(
        step,
        {
            "answer": "ok",
            "verified": True,
            "last_run": {"final_url": "https://alpha.test/final", "final_text": "ok", "visited_urls": visited},
        },
    )
    assert rec.status == "failed" and rec.verified is False and rec.output is None
    pub = receipt_public_dict(rec)
    assert "https://beta.test/secret" in pub["operator_scope_violation_urls"]
    eng = engine.CompassEngine()
    eng._active_operator_hosts = lambda: {"alpha.test"}
    assert eng._receipt_operator_host_violation(pub) is not None

    # 2. High #3: arithmetic wrapper 1 + (d > e) rejected by strict boolean guard grammar
    s1_goal = "identify which interval was longer ('1.2.3_to_1.2.8' or '1.2.8_to_1.2.11')"
    ev = engine._CompassProvenanceEvaluator(
        {"d": "G", "e": "G"}, {"d": 1, "e": 2},
        goal_text=s1_goal, input_origins={"d": {"leaf.d"}, "e": {"leaf.e"}},
    )
    assert ev._ifexp_shape(ast.parse("'1.2.3_to_1.2.8' if 1 + (d > e) else '1.2.8_to_1.2.11'", mode="eval").body) != "G"
    assert ev._ifexp_shape(ast.parse("'1.2.3_to_1.2.8' if d > e else '1.2.8_to_1.2.11'", mode="eval").body) == "G"

    # 3. High #2: patio tables on IKEA.com and items in my shopping basket are external_commit
    assert safety.classify_effect("Order the patio tables on IKEA.com", "read_only") == "external_commit"
    assert safety.classify_effect("Order the items in my shopping basket", "read_only") == "external_commit"
    assert safety.classify_effect("Order the items by size", "read_only") == "read_only"
    assert safety.classify_effect("Order the list of products", "read_only") == "read_only"

    # 4. Medium #10: 3-scalar fixed-point rescue keeps all 3 scalars within 48,000 chars
    eng10 = engine.CompassEngine()
    s1, s2, s3 = "file-one-alpha.tar.gz", "file-two-beta.tar.gz", "file-three-gamma.tar.gz"
    base = ("x" * 47900) + "\n" + s1 + "\n" + ("y" * 40) + "\n" + s2 + "\n"
    raw = base + ("z" * 4000) + "\n" + s3 + "\n"
    pub10 = {"page_text_excerpt": base[:48000], "page_excerpt": base[:48000], "evidence": {"page_excerpt": base[:48000]}}
    eng10._raw_final_texts[id(pub10)] = raw
    eng10._cited_leaf_evidence = lambda s: [({"id": "r"}, pub10)]
    eng10._attach_final_answer_source_lines(type("A", (), {"sources": ["r"]})(), {"a": s1, "b": s2, "c": s3})
    assert len(pub10["page_excerpt"]) <= 48000
    assert s1 in pub10["page_excerpt"] and s2 in pub10["page_excerpt"] and s3 in pub10["page_excerpt"]


def test_astra_r8_all_4_counterexamples():
    # 1. High #7: runtime enrichment with 49 allowed + 1 off-scope + final URL still preserves off-scope host before cap
    out = {
        "final_url": "https://alpha.test/final",
        "visited_urls": [f"https://alpha.test/p{i}" for i in range(49)] + ["https://beta.test/secret"],
    }
    runtime._enrich_navigation_provenance(out, allowed_origins=["https://alpha.test"])
    assert "https://beta.test/secret" in (out.get("visited_host_urls") or [])
    step = contract.StepSpec(id="s1", site="alpha.test", task="read", operator_allowed_hosts=("alpha.test",))
    rec = contract.receipt_from_solve(step, {"answer": "ok", "verified": True, "last_run": out})
    assert rec.status == "failed" and rec.verified is False and rec.output is None
    assert "https://beta.test/secret" in (rec.evidence.get("operator_scope_violation_urls") or [])

    # 2. High #3: nested comparison `(d == d) == (e == e)` rejected
    s1_goal = "identify which interval was longer ('1.2.3_to_1.2.8' or '1.2.8_to_1.2.11')"
    ev = engine._CompassProvenanceEvaluator(
        {"d": "G", "e": "G"}, {"d": 1, "e": 2},
        goal_text=s1_goal, input_origins={"d": {"leaf.d"}, "e": {"leaf.e"}},
    )
    assert ev._ifexp_shape(ast.parse("'1.2.3_to_1.2.8' if (d == d) == (e == e) else '1.2.8_to_1.2.11'", mode="eval").body) != "G"

    # 3. High #2: "Order the list of groceries from Tesco" is external_commit
    assert safety.classify_effect("Order the list of groceries from Tesco", "read_only") == "external_commit"
    assert safety.classify_effect("Order the list of products", "read_only") == "read_only"

    # 4. Medium #10: double-spaced scalar preserved verbatim AND genuine 2-pass fixed-point rescue
    eng10 = engine.CompassEngine()
    s1 = "Package  Release 2026"
    s2 = "file-two-beta-long-name-0001.tar.gz"
    s3 = "file-three-gamma-long-name-0002.tar.gz"
    # Place s1 so it survives the first cut (48000 - len(tail1)), then gets pushed past the cut by rescuing s2!
    base = ("x" * 47910) + "\n" + s1 + "\n" + ("y" * 20) + "\n" + s2 + "\n"
    raw = base + ("z" * 4000) + "\n" + s3 + "\n"
    pub10 = {"page_text_excerpt": base[:48000], "page_excerpt": base[:48000], "evidence": {"page_excerpt": base[:48000]}}
    eng10._raw_final_texts[id(pub10)] = raw
    eng10._cited_leaf_evidence = lambda s: [({"id": "r"}, pub10)]
    eng10._attach_final_answer_source_lines(type("A", (), {"sources": ["r"]})(), {"a": s1, "b": s2, "c": s3})
    assert len(pub10["page_excerpt"]) <= 48000
    assert s1 in pub10["page_excerpt"] and s2 in pub10["page_excerpt"] and s3 in pub10["page_excerpt"]


def test_astra_r9_all_4_counterexamples():
    # 1. High #7: http://alpha.test vs https://alpha.test (port 80 vs 443) preserved distinctly across 50-URL cap
    out = {
        "final_url": "https://alpha.test/final",
        "visited_urls": [f"https://alpha.test/p{i}" for i in range(49)] + ["http://alpha.test/plain"],
        "document_responses": [
            {"url": "https://gamma.test/hop", "status": 302, "location": "https://alpha.test/p1"},
        ],
    }
    runtime._enrich_navigation_provenance(out, allowed_origins=["https://alpha.test"])
    host_urls = out.get("visited_host_urls") or []
    assert "http://alpha.test/plain" in host_urls
    assert "https://gamma.test/hop" in host_urls
    step = contract.StepSpec(id="s1", site="alpha.test", task="read", operator_allowed_hosts=("alpha.test:443",))
    rec = contract.receipt_from_solve(step, {"answer": "ok", "verified": True, "last_run": out})
    assert rec.status == "failed" and rec.verified is False and rec.output is None
    assert "http://alpha.test/plain" in (rec.evidence.get("operator_scope_violation_urls") or [])

    # 2. High #3: tautological disjunction `d >= e or d < e` rejected
    s1_goal = "identify which interval was longer ('1.2.3_to_1.2.8' or '1.2.8_to_1.2.11')"
    ev = engine._CompassProvenanceEvaluator(
        {"d": "G", "e": "G"}, {"d": 1, "e": 2},
        goal_text=s1_goal, input_origins={"d": {"leaf.d"}, "e": {"leaf.e"}},
    )
    assert ev._ifexp_shape(ast.parse("'1.2.3_to_1.2.8' if (d >= e or d < e) else '1.2.8_to_1.2.11'", mode="eval").body) != "G"

    # 3. High #2: parenthetical vendor "Order the list of groceries (from Tesco)" is external_commit
    assert safety.classify_effect("Order the list of groceries (from Tesco)", "read_only") == "external_commit"
    assert safety.classify_effect("Order the list of products", "read_only") == "read_only"

    # 4. Medium #10: multiline scalar preserved verbatim without collapsing internal newline
    eng10 = engine.CompassEngine()
    multi = "Line One\nLine Two"
    late = "late-scalar-token.tar.gz"
    base = ("x" * 47960) + multi + ("x" * 30)
    raw = base + ("z" * 4000) + "\n" + late + "\n"
    pub10 = {"page_text_excerpt": base[:48000], "page_excerpt": base[:48000], "evidence": {"page_excerpt": base[:48000]}}
    eng10._raw_final_texts[id(pub10)] = raw
    eng10._cited_leaf_evidence = lambda s: [({"id": "r"}, pub10)]
    eng10._attach_final_answer_source_lines(type("A", (), {"sources": ["r"]})(), {"a": multi, "b": late})
    assert len(pub10["page_excerpt"]) <= 48000
    assert multi in pub10["page_excerpt"] and late in pub10["page_excerpt"]


def test_astra_r10_all_3_counterexamples():
    # 1. High #7: scheme-relative Location + object-valued redirect_chain entry both captured in visited_host_urls
    out = {
        "final_url": "https://alpha.test/final",
        "visited_urls": [f"https://alpha.test/p{i}" for i in range(49)],
        "document_responses": [
            {"url": "https://alpha.test/go", "status": 302, "location": "//beta.test/jump",
             "redirect_chain": [{"url": "https://gamma.test/hop"}]},
        ],
    }
    runtime._enrich_navigation_provenance(out, allowed_origins=["https://alpha.test"])
    host_urls = out.get("visited_host_urls") or []
    assert "https://beta.test/jump" in host_urls
    assert "https://gamma.test/hop" in host_urls
    step = contract.StepSpec(id="s1", site="alpha.test", task="read", operator_allowed_hosts=("alpha.test",))
    rec = contract.receipt_from_solve(step, {"answer": "ok", "verified": True, "last_run": out})
    assert rec.status == "failed" and rec.verified is False and rec.output is None

    # 2. High #3: contradiction `d >= e and d < e` rejected, while 3-way `a >= b and a >= c` still grounds
    s1_goal = "identify which interval was longer ('1.2.3_to_1.2.8' or '1.2.8_to_1.2.11')"
    ev = engine._CompassProvenanceEvaluator(
        {"d": "G", "e": "G"}, {"d": 1, "e": 2},
        goal_text=s1_goal, input_origins={"d": {"leaf.d"}, "e": {"leaf.e"}},
    )
    assert ev._ifexp_shape(ast.parse("'1.2.3_to_1.2.8' if (d >= e and d < e) else '1.2.8_to_1.2.11'", mode="eval").body) != "G"
    m5_goal = "identify the longest consecutive interval ('3.5.0_to_3.6.0', '3.6.0_to_3.7.0', or '3.7.0_to_3.8.0')"
    ev3 = engine._CompassProvenanceEvaluator(
        {"a": "G", "b": "G", "c": "G"}, {"a": 10, "b": 30, "c": 20},
        goal_text=m5_goal, input_origins={"a": {"leaf.a"}, "b": {"leaf.b"}, "c": {"leaf.c"}},
    )
    assert ev3._ifexp_shape(
        ast.parse("'3.5.0_to_3.6.0' if a >= b and a >= c else ('3.6.0_to_3.7.0' if b >= c else '3.7.0_to_3.8.0')", mode="eval").body
    ) == "G"

    # 3. High #2: newline-separated `(from Tesco)` is external_commit
    assert safety.classify_effect("Order the list of groceries\n(from Tesco)", "read_only") == "external_commit"
    assert safety.classify_effect("Order the list of products", "read_only") == "read_only"


def test_astra_r11_all_3_counterexamples():
    # 1. High #7: redirect_to AND headers.Location encodings both fail operator scope after 50-URL cap
    for doc_row in (
        {"url": "https://alpha.test/go", "status": 302, "redirect_to": "https://beta.test/off"},
        {"url": "https://alpha.test/go", "status": 302, "headers": {"Location": "https://beta.test/off"}},
        {"url": "https://alpha.test/go", "status": 302, "headers": [{"name": "Location", "value": "//beta.test/off"}]},
    ):
        out = {
            "final_url": "https://alpha.test/final",
            "visited_urls": [f"https://alpha.test/p{i}" for i in range(49)],
            "document_responses": [doc_row],
        }
        runtime._enrich_navigation_provenance(out, allowed_origins=["https://alpha.test"])
        step = contract.StepSpec(id="s1", site="alpha.test", task="read", operator_allowed_hosts=("alpha.test",))
        rec = contract.receipt_from_solve(step, {"answer": "ok", "verified": True, "last_run": out})
        assert rec.status == "failed" and rec.verified is False and rec.output is None

    # 2. High #3: transitive cycle `a > b and b > c and c > a`, constant contradiction `a < 1 and a > 2`,
    # and dead chained branch are ALL rejected; legitimate 4-way max still passes
    s1_goal = "identify which interval was longer ('1.2.3_to_1.2.8' or '1.2.8_to_1.2.11')"
    ev = engine._CompassProvenanceEvaluator(
        {"a": "G", "b": "G", "c": "G"}, {"a": 1, "b": 2, "c": 3},
        goal_text=s1_goal, input_origins={"a": {"leaf.a"}, "b": {"leaf.b"}, "c": {"leaf.c"}},
    )
    assert ev._ifexp_shape(ast.parse("'1.2.3_to_1.2.8' if (a > b and b > c and c > a) else '1.2.8_to_1.2.11'", mode="eval").body) != "G"
    assert ev._ifexp_shape(ast.parse("'1.2.3_to_1.2.8' if (a < 1 and a > 2) else '1.2.8_to_1.2.11'", mode="eval").body) != "G"
    assert ev._ifexp_shape(ast.parse("'1.2.3_to_1.2.8' if (a >= b and b >= a and a != b) else '1.2.8_to_1.2.11'", mode="eval").body) != "G"
    m5_goal = "identify the longest consecutive interval ('3.5.0_to_3.6.0', '3.6.0_to_3.7.0', or '3.7.0_to_3.8.0')"
    ev3 = engine._CompassProvenanceEvaluator(
        {"a": "G", "b": "G", "c": "G"}, {"a": 10, "b": 30, "c": 20},
        goal_text=m5_goal, input_origins={"a": {"leaf.a"}, "b": {"leaf.b"}, "c": {"leaf.c"}},
    )
    assert ev3._ifexp_shape(
        ast.parse("'3.5.0_to_3.6.0' if a >= b else ('3.6.0_to_3.7.0' if a < b else '3.7.0_to_3.8.0')", mode="eval").body
    ) != "G"
    assert ev3._ifexp_shape(
        ast.parse("'3.5.0_to_3.6.0' if a >= b and a >= c else ('3.6.0_to_3.7.0' if b >= c else '3.7.0_to_3.8.0')", mode="eval").body
    ) == "G"

    # 3. High #2: multiline & arbitrary-preposition purchase ("Order the list of\ngroceries through Tesco") is external_commit
    for bad in (
        "Order the list of\ngroceries through Tesco",
        "Order the list of groceries through Tesco",
        "Order the list of groceries through tesco",
        "Order the list of Tesco",
        "Order the list of groceries, using Tesco",
    ):
        assert safety.classify_effect(bad, "read_only") == "external_commit", bad
    for ok in ("Order the list of products", "Order the table of products", "Order the rows", "Order the search results"):
        assert safety.classify_effect(ok, "read_only") == "read_only", ok


def test_astra_r12_all_3_counterexamples():
    # 1. High #2: bare "Order the table" is external_commit; "Order the table of products" stays read_only
    assert safety.classify_effect("Order the table", "read_only") == "external_commit"
    assert safety.classify_effect("Order the table of products", "read_only") == "read_only"

    # 2. High #7: dict redirect entry with url + to + final_url collects ALL populated fields
    out = {
        "final_url": "https://alpha.test/final",
        "visited_urls": [f"https://alpha.test/p{i}" for i in range(49)],
        "document_responses": [
            {
                "url": "https://alpha.test/go",
                "status": 302,
                "redirect_chain": [{"url": "https://alpha.test/hop", "to": "https://beta.test/off", "final_url": "https://gamma.test/end"}],
            },
        ],
    }
    runtime._enrich_navigation_provenance(out, allowed_origins=["https://alpha.test"])
    host_urls = out.get("visited_host_urls") or []
    assert "https://beta.test/off" in host_urls and "https://gamma.test/end" in host_urls
    step = contract.StepSpec(id="s1", site="alpha.test", task="read", operator_allowed_hosts=("alpha.test",))
    rec = contract.receipt_from_solve(step, {"answer": "ok", "verified": True, "last_run": out})
    assert rec.status == "failed" and rec.verified is False and rec.output is None

    # 3. High #3: signed numeric literals (`a < -2 and a > -1`) AND >6-guard chain fail closed
    s1_goal = "identify which interval was longer ('1.2.3_to_1.2.8' or '1.2.8_to_1.2.11')"
    ev = engine._CompassProvenanceEvaluator(
        {"a": "G"}, {"a": 0}, goal_text=s1_goal, input_origins={"a": {"leaf.a"}},
    )
    assert ev._ifexp_shape(ast.parse("'1.2.3_to_1.2.8' if (a < -2 and a > -1) else '1.2.8_to_1.2.11'", mode="eval").body) != "G"
    # 7-guard chain with unreachable final `else` fails closed instead of returning True past search budget
    labels = [f"1.0.{i}_to_1.0.{i+1}" for i in range(8)]
    long_goal = "choose (" + ", ".join(f"'{lbl}'" for lbl in labels) + ")"
    expr_str = (
        f"'{labels[0]}' if a == 0 else ("
        f"'{labels[1]}' if a == 1 else ("
        f"'{labels[2]}' if a == 2 else ("
        f"'{labels[3]}' if a == 3 else ("
        f"'{labels[4]}' if a == 4 else ("
        f"'{labels[5]}' if a >= 0 else ("
        f"'{labels[6]}' if a < 0 else '{labels[7]}'))))))"
    )
    ev_long = engine._CompassProvenanceEvaluator(
        {"a": "G"}, {"a": 99}, goal_text=long_goal, input_origins={"a": {"leaf.a"}},
    )
    node_long = ast.parse(expr_str, mode="eval").body
    assert engine._goal_choice_ifexp_valid(node_long, ev_long.names, ev_long.goal_text, ev_long._source_paths) is False
    assert ev_long._ifexp_shape(node_long) != "G"

    # Astra R13: goal wording "choose" (triggering super() inherited grounding) must still fail closed
    # on signed contradictory bounds AND on a 9-conjunct guard exceeding the 8-conjunct budget
    choose_goal = "choose '1.2.3_to_1.2.8' or '1.2.8_to_1.2.11'"
    ev_choose = engine._CompassProvenanceEvaluator(
        {"a": "G"}, {"a": 0}, goal_text=choose_goal, input_origins={"a": {"leaf.a"}},
    )
    assert ev_choose._ifexp_shape(
        ast.parse("'1.2.3_to_1.2.8' if (a < -2 and a > -1) else '1.2.8_to_1.2.11'", mode="eval").body
    ) != "G"
    nine_names = {f"v{i}": "G" for i in range(9)}
    nine_vals = {f"v{i}": i + 1 for i in range(9)}
    nine_origins = {f"v{i}": {f"leaf.v{i}"} for i in range(9)}
    nine_guard = " and ".join(f"v{i} > 0" for i in range(9))
    ev_nine = engine._CompassProvenanceEvaluator(
        nine_names, nine_vals, goal_text=choose_goal, input_origins=nine_origins,
    )
    assert ev_nine._ifexp_shape(
        ast.parse(f"'1.2.3_to_1.2.8' if ({nine_guard}) else '1.2.8_to_1.2.11'", mode="eval").body
    ) != "G"

    # Astra R14: nested `then`-branch conditionals validated along their actual true/false guard path
    then_goal = "choose ('1.0_to_2.0', '2.0_to_3.0', or '3.0_to_4.0')"
    ev_then = engine._CompassProvenanceEvaluator(
        {"a": "G"}, {"a": 5}, goal_text=then_goal, input_origins={"a": {"leaf.a"}},
    )
    # Impossible inner `then` branch (`a >= 0` and `a < -1`) must be rejected
    assert ev_then._ifexp_shape(
        ast.parse("('1.0_to_2.0' if a < -1 else '2.0_to_3.0') if a >= 0 else '3.0_to_4.0'", mode="eval").body
    ) != "G"
    # Reachable inner `then` branch (`a >= 0` and `a > 1`, `0 <= a <= 1`, `a < 0`) must ground cleanly
    assert ev_then._ifexp_shape(
        ast.parse("('1.0_to_2.0' if a > 1 else '2.0_to_3.0') if a >= 0 else '3.0_to_4.0'", mode="eval").body
    ) == "G"

    # Astra R15: membership (`in`/`not in`) and identity (`is`/`is not`) guards fail closed,
    # and distinct scalar constants (`a == True and a == False`) are proven contradictory
    ev_in = engine._CompassProvenanceEvaluator(
        {"a": "G"}, {"a": 1}, goal_text=then_goal, input_origins={"a": {"leaf.a"}},
    )
    assert ev_in._ifexp_shape(
        ast.parse("('1.0_to_2.0' if (a == 1 and a in [1, 2]) else '2.0_to_3.0') if a == 1 else '3.0_to_4.0'", mode="eval").body
    ) != "G"
    assert ev_in._ifexp_shape(
        ast.parse("'1.0_to_2.0' if (a == True and a == False) else '2.0_to_3.0'", mode="eval").body
    ) != "G"

    # Astra R16: incompatible types (`a == None and a < 0`, `a == 'x' and a < 0`) and empty string
    # intervals (`'x' < a < 'x\\x00'`, `a < ''`, `a < '\\x00' and a != ''`) must fail closed
    for expr in (
        "'1.0_to_2.0' if (a == None and a < 0) else '2.0_to_3.0'",
        "'1.0_to_2.0' if (a == 'x' and a < 0) else '2.0_to_3.0'",
        "'1.0_to_2.0' if ('x' < a < 'x\\x00') else '2.0_to_3.0'",
        "'1.0_to_2.0' if (a < '') else '2.0_to_3.0'",
        "'1.0_to_2.0' if (a < '\\x00' and a != '') else '2.0_to_3.0'",
    ):
        assert ev_in._ifexp_shape(ast.parse(expr, mode="eval").body) != "G", expr
    # Non-empty string interval (`'x' < a < 'x\\x00\\x00'`) still grounds cleanly
    ev_str = engine._CompassProvenanceEvaluator(
        {"a": "G"}, {"a": "x\x00"}, goal_text=then_goal, input_origins={"a": {"leaf.a"}},
    )
    assert ev_str._ifexp_shape(
        ast.parse("'1.0_to_2.0' if ('x' < a < 'x\\x00\\x00') else '2.0_to_3.0'", mode="eval").body
    ) == "G"

    # Astra R17: multiple `!=` exclusions that jointly exhaust a finite string interval must fail closed
    for expr in (
        "'1.0_to_2.0' if (a <= '\\x00' and a != '' and a != '\\x00') else '2.0_to_3.0'",
        "'1.0_to_2.0' if ('x' <= a <= 'x\\x00' and a != 'x' and a != 'x\\x00') else '2.0_to_3.0'",
    ):
        assert ev_str._ifexp_shape(ast.parse(expr, mode="eval").body) != "G", expr
    ev_ph = engine._CompassProvenanceEvaluator(
        {"a": "G", "b": "G", "c": "G"}, {"a": "z", "b": "z", "c": "z"},
        goal_text=then_goal, input_origins={"a": {"leaf.a"}, "b": {"leaf.b"}, "c": {"leaf.c"}},
    )
    assert ev_ph._ifexp_shape(
        ast.parse("'1.0_to_2.0' if (a <= '\\x00' and b <= '\\x00' and c <= '\\x00' and a != b and b != c and a != c) else '2.0_to_3.0'", mode="eval").body
    ) != "G"

    # Astra R18: adjacent Python floats / huge adjacent ints with no representable witness fail closed
    ev_num = engine._CompassProvenanceEvaluator(
        {"a": "G"}, {"a": 1.0}, goal_text=then_goal, input_origins={"a": {"leaf.a"}},
    )
    for expr in (
        "'1.0_to_2.0' if (0.5 <= a <= 0.5000000000000001 and a != 0.5 and a != 0.5000000000000001) else '2.0_to_3.0'",
        "'1.0_to_2.0' if (0.5 < a < 0.5000000000000001) else '2.0_to_3.0'",
        "'1.0_to_2.0' if (0.0 < a < 5e-324) else '2.0_to_3.0'",
        "'1.0_to_2.0' if (100000000000000000000 < a < 100000000000000000001) else '2.0_to_3.0'",
    ):
        assert ev_num._ifexp_shape(ast.parse(expr, mode="eval").body) != "G", expr
    # Non-empty float interval (`0.5 < a < 0.5000000000000002`, witness `0.5000000000000001`) grounds cleanly
    assert ev_num._ifexp_shape(
        ast.parse("'1.0_to_2.0' if (0.5 < a < 0.5000000000000002) else '2.0_to_3.0'", mode="eval").body
    ) == "G"

    # Astra R19: input-free arithmetic / string / planner-constant endpoints fold via bounded `evaluate`
    for expr in (
        "'1.0_to_2.0' if ((0.25 + 0.25) < a < 0.5000000000000001) else '2.0_to_3.0'",
        "'1.0_to_2.0' if ('x' < a < ('x' + '\\x00')) else '2.0_to_3.0'",
    ):
        assert ev_num._ifexp_shape(ast.parse(expr, mode="eval").body) != "G", expr
    ev_const_in = engine._CompassProvenanceEvaluator(
        {"a": "G", "lo": "C"}, {"a": 1.0, "lo": 0.5},
        goal_text=then_goal, input_origins={"a": {"leaf.a"}},
    )
    assert ev_const_in._ifexp_shape(
        ast.parse("'1.0_to_2.0' if (lo < a < 0.5000000000000001) else '2.0_to_3.0'", mode="eval").body
    ) != "G"

    # Astra R20: call-target shadowing (`size_bytes('1 B') < size_bytes < ...`) and short-circuited
    # operands (`(lo or b) < a < hi`) must both fold / fail closed
    ev_shadow = engine._CompassProvenanceEvaluator(
        {"size_bytes": "G"}, {"size_bytes": 5},
        goal_text=then_goal, input_origins={"size_bytes": {"leaf.size_bytes"}},
    )
    assert ev_shadow._ifexp_shape(
        ast.parse("'1.0_to_2.0' if (size_bytes('1 B') < size_bytes < 1.0000000000000002) else '2.0_to_3.0'", mode="eval").body
    ) != "G"
    # Legitimate guard referencing a grounded variable named `size_bytes` still grounds cleanly
    assert ev_shadow._ifexp_shape(
        ast.parse("'1.0_to_2.0' if (size_bytes > size_bytes('1 B')) else '2.0_to_3.0'", mode="eval").body
    ) == "G"
    ev_short = engine._CompassProvenanceEvaluator(
        {"a": "G", "b": "G", "lo": "C", "hi": "C"},
        {"a": 1.0, "b": 2.0, "lo": 0.5, "hi": 0.5000000000000001},
        goal_text=then_goal, input_origins={"a": {"leaf.a"}, "b": {"leaf.b"}},
    )
    assert ev_short._ifexp_shape(
        ast.parse("'1.0_to_2.0' if ((lo or b) < a < hi) else '2.0_to_3.0'", mode="eval").body
    ) != "G"

    # Astra R21: container-literal tricks (`len([len])`, dict/sum `key=` data read), `0 * a` / `a - a`,
    # AND end-to-end `CompassEngine._compute_provenance` positive control for `size_bytes > size_bytes('1 B')`
    eng = engine.CompassEngine()
    eng._goal_text = then_goal
    eng.values["leaf"] = {
        "status": "ok",
        "grounded": True,
        "receipt_origin": "leaf",
        "output": {"len": 9, "a": 5, "b": 2, "size_bytes": 5},
    }
    act_len = engine.CompassAction(
        type="compute",
        inputs={"len": "@leaf.output.len", "a": "@leaf.output.a"},
        expression="'1.0_to_2.0' if (len([len]) < a < 1.0000000000000002) else '2.0_to_3.0'",
    )
    prov_len, _ = eng._compute_provenance(act_len, {"len": 9, "a": 5}, output_value="2.0_to_3.0")
    assert prov_len != "G"
    act_key = engine.CompassAction(
        type="compute",
        inputs={"size_bytes": "n", "b": "@leaf.output.b", "a": "@leaf.output.a"},
        expression="'1.0_to_2.0' if ({'x': sum([{'n': 1}], key=size_bytes), 'y': b}['x'] < a < 1.0000000000000002) else '2.0_to_3.0'",
    )
    prov_key, _ = eng._compute_provenance(act_key, {"size_bytes": "n", "b": 2, "a": 5}, output_value="2.0_to_3.0")
    assert prov_key != "G"
    act_pos = engine.CompassAction(
        type="compute",
        inputs={"size_bytes": "@leaf.output.size_bytes"},
        expression="'1.0_to_2.0' if (size_bytes > size_bytes('1 B')) else '2.0_to_3.0'",
    )
    prov_pos, _ = eng._compute_provenance(act_pos, {"size_bytes": 5}, output_value="1.0_to_2.0")
    assert prov_pos == "G"
    # Astra R22 & R23: arbitrary arithmetic/bitwise tricks (`1 ** a`, `0 << a`, `a ** 2 >= 0`, `len(x) >= 0`)
    # fail closed under the strict grounded-operand whitelist + nonneg lower-bound constraint
    for bad_expr in (
        "'1.0_to_2.0' if (1 ** size_bytes > 0) else '2.0_to_3.0'",
        "'1.0_to_2.0' if (0 / size_bytes == 0) else '2.0_to_3.0'",
        "'1.0_to_2.0' if ((0 << size_bytes) == 0) else '2.0_to_3.0'",
        "'1.0_to_2.0' if (size_bytes ** 2 >= 0) else '2.0_to_3.0'",
        "'1.0_to_2.0' if (abs(size_bytes) >= 0) else '2.0_to_3.0'",
    ):
        act_bad = engine.CompassAction(type="compute", inputs={"size_bytes": "@leaf.output.size_bytes"}, expression=bad_expr)
        prov_bad, _ = eng._compute_provenance(act_bad, {"size_bytes": 5}, output_value="1.0_to_2.0")
        assert prov_bad != "G", bad_expr

    # Astra R24 & R25: restricted-range calls (`len`, `days_between` with literal, `date_iso` mixed
    # with vars/constants) all fail closed while homogeneous grounded-vs-grounded comparisons ground cleanly
    eng.values["leaf"]["output"].update({"d": "2020-01-01", "e": "2020-02-01", "f": "2020-03-01", "x": [1, 2], "s": "0.5 B", "n": 0.5})
    for bad_expr, inps, vals in (
        ("'1.0_to_2.0' if (days_between(d, d) == 0) else '2.0_to_3.0'", {"d": "@leaf.output.d"}, {"d": "2020-01-01"}),
        ("'1.0_to_2.0' if (days_between(d, '0001-01-01') >= 0) else '2.0_to_3.0'", {"d": "@leaf.output.d"}, {"d": "2020-01-01"}),
        ("'1.0_to_2.0' if (len(date_iso(d)) == 10) else '2.0_to_3.0'", {"d": "@leaf.output.d"}, {"d": "2020-01-01"}),
        ("'1.0_to_2.0' if (len(x) <= 1 and len(x) != 0 and len(x) != 1) else '2.0_to_3.0'", {"x": "@leaf.output.x"}, {"x": [1, 2]}),
        ("'1.0_to_2.0' if (len(x) == 1) else '2.0_to_3.0'", {"x": ["@leaf.output.d"]}, {"x": ["2020-01-01"]}),
        ("'1.0_to_2.0' if (len(x) != len(y) and len(x) <= n and len(y) <= n and n == 0.5) else '2.0_to_3.0'", {"x": "@leaf.output.x", "y": "@leaf.output.x", "n": "@leaf.output.n"}, {"x": [1], "y": [1], "n": 0.5}),
        ("'1.0_to_2.0' if (date_iso(d) != len(x)) else '2.0_to_3.0'", {"d": "@leaf.output.d", "x": "@leaf.output.x"}, {"d": "2020-01-01", "x": [1, 2]}),
        ("'1.0_to_2.0' if (date_iso(d) == v and v == 'x') else '2.0_to_3.0'", {"d": "@leaf.output.d", "v": "@leaf.output.s"}, {"d": "2020-01-01", "v": "0.5 B"}),
        ("'1.0_to_2.0' if (days_between(d, e) == None) else '2.0_to_3.0'", {"d": "@leaf.output.d", "e": "@leaf.output.e"}, {"d": "2020-01-01", "e": "2020-02-01"}),
    ):
        act_b = engine.CompassAction(type="compute", inputs=inps, expression=bad_expr)
        prov_b, _ = eng._compute_provenance(act_b, vals, output_value="1.0_to_2.0")
        assert prov_b != "G", bad_expr
    # Legitimate homogeneous grounded-vs-grounded `days_between` and `date_iso` comparisons ground cleanly
    act_dd = engine.CompassAction(
        type="compute",
        inputs={"d": "@leaf.output.d", "e": "@leaf.output.e", "f": "@leaf.output.f"},
        expression="'1.0_to_2.0' if (days_between(d, e) >= days_between(e, f)) else '2.0_to_3.0'",
    )
    prov_dd, _ = eng._compute_provenance(act_dd, {"d": "2020-01-01", "e": "2020-02-01", "f": "2020-03-01"}, output_value="1.0_to_2.0")
    assert prov_dd == "G"
    act_di = engine.CompassAction(
        type="compute",
        inputs={"d": "@leaf.output.d", "e": "@leaf.output.e"},
        expression="'1.0_to_2.0' if (date_iso(d) < date_iso(e)) else '2.0_to_3.0'",
    )
    prov_di, _ = eng._compute_provenance(act_di, {"d": "2020-01-01", "e": "2020-02-01"}, output_value="1.0_to_2.0")
    assert prov_di == "G"










def test_existence_guard_grounds_goal_status_labels_and_rejects_trivial_counts():
    """hv3 S5 (and v4 S5): `'… present' if len(where(rows, …)) > 0 else '… absent'` over a grounded listing."""
    goal = ("Determine whether exact file x-99.tar.gz exists. Return evidence_note "
            "(exactly 'archive target present' or 'archive target absent').")
    eng = engine.CompassEngine()
    eng._goal_text = goal
    eng.values["rows"] = {"status": "ok", "grounded": True, "receipt_origin": "rows",
                          "output": [{"file_name": "x-1.tar.gz"}, {"file_name": "x-2.tar.gz"}]}

    def prov(expr, inputs=None):
        inputs = inputs or {"rows": "@rows.output"}
        act = engine.CompassAction(type="compute", inputs=inputs, expression=expr)
        resolved = eng._resolve_refs(inputs)
        return eng._compute_provenance(act, resolved, output_value=compute.evaluate(expr, resolved))[0]

    present, absent = "'archive target present'", "'archive target absent'"
    for guard in ("len(where(rows, 'file_name', '==', 'x-99.tar.gz')) > 0", "len(rows) >= 1",
                  "0 < len(where(rows, 'file_name', '==', 'x-99.tar.gz'))",
                  "len(where(rows, 'file_name', '==', 'x-99.tar.gz')) == 0"):
        assert prov(f"{present} if {guard} else {absent}") == "G", guard
    for guard in ("len(where(rows, 'file_name', '==', 'x-99.tar.gz')) >= 0",
                  "len(where(rows, 'file_name', '==', 'x-99.tar.gz')) < 0",
                  "len(where(rows, 'file_name', '==', 'x-99.tar.gz')) > 0.5",
                  "len(where(rows, 'file_name', '==', 'x-99.tar.gz')) > 2",
                  "len(rows) > 0 and len(rows) == 0"):
        assert prov(f"{present} if {guard} else {absent}") != "G", guard
    # A planner-built container fixes the length; it never grounds an existence label.
    assert prov(f"{present} if len(rows) > 0 else {absent}", {"rows": ["@rows.output"]}) != "G"


def test_live_date_interval_label_forms_ground_and_trivial_aggregates_do_not():
    """hv3 S1 (zlib) and M5 (postfix) planner forms that R24/R25 hardening had silently made ungrounded."""
    goal = "Return longer_interval as exactly '1.2.3_to_1.2.8' or '1.2.8_to_1.2.11' or '1.2.11_to_1.3'."
    eng = engine.CompassEngine()
    eng._goal_text = goal
    eng.values["dates"] = {"status": "ok", "grounded": True, "receipt_origin": "dates",
                           "output": {"a": "18 July 2005", "b": "28 Apr 2013", "c": "15 Jan 2017", "e": "2 Feb 2020"}}

    def prov(expr):
        inputs = {"d": "@dates.output"}
        act = engine.CompassAction(type="compute", inputs=inputs, expression=expr)
        resolved = eng._resolve_refs(inputs)
        return eng._compute_provenance(act, resolved, output_value=compute.evaluate(expr, resolved))[0]

    ab = "date_diff_days(date_iso(d['b']), date_iso(d['a']))"
    bc = "date_diff_days(date_iso(d['c']), date_iso(d['b']))"
    ce = "date_diff_days(date_iso(d['e']), date_iso(d['c']))"
    l1, l2, l3 = "'1.2.3_to_1.2.8'", "'1.2.8_to_1.2.11'", "'1.2.11_to_1.3'"
    assert prov(f"{l1} if {ab} > {bc} else {l2}") == "G"
    assert prov(f"{l1} if {ab} >= max([{bc}, {ce}]) else {l2} if {bc} >= {ce} else {l3}") == "G"
    # v4 S1 (netlib) form: site-specific date text parsed with an explicit constant strptime format.
    sab = "date_diff_days(date_iso(strptime(d['b'], '%d %b %Y')), date_iso(strptime(d['a'], '%d %B %Y')))"
    sbc = "date_diff_days(strptime(d['c'], '%d %b %Y'), strptime(d['b'], '%d %b %Y'))"
    assert prov(f"{l1} if {sab} > {sbc} else {l2}") == "G"
    same = "date_diff_days(strptime(d['b'], '%d %b %Y'), strptime(d['b'], '%d %b %Y'))"
    assert prov(f"{l1} if {same} < {sbc} else {l2}") != "G"
    for trivial in (f"{l1} if {ab} >= max([{ab}, {bc}]) else {l2}",
                    f"{l1} if {ab} <= min([{bc}, {ab}]) else {l2}",
                    f"{l1} if {ab} > {ab} else {l2}",
                    f"{l1} if date_diff_days(date_iso(d['a']), date_iso(d['a'])) > {bc} else {l2}"):
        assert prov(trivial) != "G", trivial
