"""Regression tests for precision fixes in grounding, exact reuse, accounting and deadlines."""
import time

import pytest

from atlas import llm, scriptgen as sg, store
from atlas.contract import (coerce_records_schema_types, receipt_from_solve, validate_records_grounding,
                            validate_value_grounding)
from test_contract_requests import SITE, TwoAttemptWorld


def value_grounded(value, **kw):
    page_text = kw.pop("page_text_folded", "")
    return validate_value_grounding(value, page_text, **kw)


def test_earlier_page_snapshots_are_limited_to_the_allowed_host():
    snapshots = [{"url": "https://evil.test/offsite", "title": "", "text": "secret 42", "links": []}]
    grounded, _note = value_grounded(
        "42", page_url="https://site.test/final", page_snapshots=snapshots, allowed_host="site.test")
    assert not grounded
    snapshots[0]["url"] = "https://site.test/earlier"
    grounded, note = value_grounded(
        "42", page_url="https://site.test/final", page_snapshots=snapshots, allowed_host="site.test")
    assert grounded and "https://site.test/earlier" in (note or "")


def test_numeric_scalars_are_compared_as_whole_currency_aware_values():
    network = [{"url": "https://site.test/api", "status": 200, "json": {"quantity": 1e-5}}]
    grounded, _ = value_grounded("1", page_url="https://site.test/page", network_json=network)
    assert not grounded
    grounded, _ = value_grounded("1e-5", page_url="https://site.test/page", network_json=network)
    assert grounded

    assert not value_grounded("5", page_text_folded="ratio .5", page_url="https://site.test/page")[0]
    assert value_grounded(".5", page_text_folded="ratio .5", page_url="https://site.test/page")[0]
    assert not value_grounded("USD 12", page_text_folded="EUR 12", page_url="https://site.test/page")[0]
    assert value_grounded("12", page_text_folded="EUR 12", page_url="https://site.test/page")[0]
    assert not value_grounded("USD -12", page_text_folded="charge -$12", page_url="https://site.test/page")[0]
    assert value_grounded("USD -12", page_text_folded="charge -$12 USD", page_url="https://site.test/page")[0]
    assert not value_grounded("12", page_text_folded="charge -$12", page_url="https://site.test/page")[0]


def test_href_grounding_compares_the_url_resolved_against_its_page():
    links = [["Manual", "https://docs.test/manual"], ["SKU", "https://site.test/sku/AB"]]
    common = {"final_links": links, "page_url": "https://site.test/start", "allowed_host": "site.test"}
    assert not value_grounded("/manual", **common)[0]
    assert not value_grounded("/sku/ab", **common)[0]
    grounded, note = value_grounded("/sku/AB", **common)
    assert grounded
    assert 'captured href "https://site.test/sku/AB"' in (note or "")
    grounded, _ = value_grounded("https://site.test/manual", final_links=[["M", "/manual#section"]], **{
        k: v for k, v in common.items() if k != "final_links"})
    assert grounded


def test_url_claims_are_case_preserving_in_every_evidence_source():
    page = "https://site.test/start"
    sources = {
        "visible text": {"page_text_folded": "Open /sku/AB now"},
        "href": {"final_links": [["SKU", "https://site.test/sku/AB"]]},
        "attribute": {"attribute_values": ["/sku/AB"]},
        "attribute detail": {"attribute_details": [["a", "title", "/sku/AB"]]},
        "input value": {"attribute_details": [["input", "value", "/sku/AB"]]},
        "title": {"final_title_folded": "/sku/AB"},
        "snapshot": {"page_snapshots": [{"url": "https://site.test/earlier", "title": "/sku/AB",
                                         "text": "Open /sku/AB", "links": [["x", "/sku/AB"]],
                                         "attributes": ["/sku/AB"]}]},
        "json": {"network_json": [{"url": "https://site.test/api", "status": 200, "json": {"u": "/sku/AB"}}]},
        "download": {"download_vals": {"/sku/ab"}, "raw_download_vals": ["/sku/AB"]},
        "quote": {"evidence_quotes": {"/sku/ab"}, "raw_evidence_quotes": ["/sku/AB"]},
    }
    for name, kw in sources.items():
        common = {"page_url": page, "allowed_host": "site.test", **kw}
        assert value_grounded("/sku/AB", **common)[0], name
        assert not value_grounded("/sku/ab", **common)[0], name
        assert not value_grounded("https://site.test/sku/ab", **common)[0], name
    # host case still folds
    assert value_grounded("https://SITE.test/sku/AB", page_url=page, attribute_values=["/sku/AB"])[0]
    # folded-only download/quote sets never ground a URL claim
    assert not value_grounded("/sku/ab", page_url=page, download_vals={"/sku/ab"})[0]
    assert not value_grounded("/sku/ab", page_url=page, evidence_quotes={"/sku/ab"})[0]
    # record fields get the same rule
    assert validate_records_grounding([{"u": "/sku/AB"}], "x", page_url=page, attribute_values=["/sku/AB"]) is None
    why = validate_records_grounding([{"u": "/sku/ab"}], "x", page_url=page, attribute_values=["/sku/AB"])
    assert why and "not grounded" in why


def test_solver_input_value_url_claim_is_case_preserving():
    res = {"answer": "/sku/ab", "final_url": "https://site.test/start", "final_text": "Form",
           "final_inputs": [["SKU", "/sku/AB"]], "final_attributes": ["/sku/AB"],
           "final_attribute_details": [["input", "value", "/sku/AB"]], "final_links": []}
    assert sg.grounding(res, "site.test")
    res["answer"] = "/sku/AB"
    assert sg.grounding(res, "site.test") is None


def test_verifier_answer_fields_are_coerced_and_validated_after_replacement():
    res = {"answer": {"rating": 4.5}, "final_text": "rating 4.5", "final_links": [], "downloads": []}
    vj = {"verdict": "pass", "answer_fields": {"rating": "4.5"}}
    bad = sg.apply_quote(res, vj, schema={"properties": {"rating": {"type": "number"}}})
    assert bad is None
    assert res["answer"] == {"rating": 4.5}
    assert isinstance(res["answer"]["rating"], float)

    res = {"answer": {"rating": 4.5}, "final_text": "rating high", "final_links": [], "downloads": []}
    vj = {"verdict": "pass", "answer_fields": {"rating": "high"}}
    bad = sg.apply_quote(res, vj, schema={"properties": {"rating": {"type": "number"}}})
    assert bad and "schema type number" in bad


def test_verifier_record_lists_are_type_validated_after_coercion():
    schema = {"price": "int"}
    res = {"answer": [{"price": "unknown"}], "final_text": "unknown", "final_links": [], "downloads": []}
    bad = sg.apply_quote(res, {"verdict": "pass"}, schema=schema)
    assert bad and "schema type integer" in bad

    res = {"answer": [{"price": "12"}], "final_text": "12", "final_links": [], "downloads": []}
    bad = sg.apply_quote(res, {"verdict": "pass"}, schema=schema)
    assert bad is None and res["answer"] == [{"price": 12}]


def test_persistent_exact_reuse_is_bound_to_the_output_contract(monkeypatch, tmp_path):
    monkeypatch.setenv("ATLAS_HTTP", "0")
    world = TwoAttemptWorld(monkeypatch, tmp_path, [{}])
    store.conn().execute("INSERT INTO active(site, version, changed_at, reason) VALUES(?,?,?,?)",
                         (SITE, 1, "now", "test")).connection.commit()
    calls = 0
    original = world.call

    def counted(model, system, user, **kw):
        nonlocal calls
        calls += 1
        got = original(model, system, user, **kw)
        if system is sg.VERIFIER:
            got["json"]["answer_span"] = ""  # no quote rewrite: an exact repeat is truly zero-call
        return got

    monkeypatch.setattr(sg.llm, "call", counted)
    base = {"id": "t", "site": SITE, "start_url": f"https://{SITE}/",
            "task": "What is the total on the service page?", "answer_format": "with the pound sign"}
    first = sg.solve_script(dict(base), "fake", reuse=True)
    assert first["verified"], first.get("errors")
    after_first = calls

    same = sg.solve_script(dict(base), "fake", reuse=True)
    assert same["reuse"] == "exact", (same.get("errors"), same.get("match"), same.get("reuse"), same.get("verified"))
    assert calls == after_first

    changed = dict(base, answer_format="digits only")
    different = sg.solve_script(changed, "fake", reuse=True)
    assert different["reuse"] != "exact"
    assert calls > after_first
    assert different["verified"]


def test_leaf_spend_counts_real_attempts_and_reports_held_reservations(monkeypatch, tmp_path):
    class CostWorld(TwoAttemptWorld):
        def call(self, model, system, user, **kw):
            got = super().call(model, system, user, **kw)
            if system is sg.VERIFIER:
                got.update(usd=0.01, attempts=1)
            else:
                got.update(usd=0.02, attempts=2, usd_reserved=0.04)
            return got

    world = CostWorld(monkeypatch, tmp_path, [{}])
    task = {"id": "t", "site": SITE, "start_url": f"https://{SITE}/", "task": "What is the total?"}
    out = sg.solve_script(task, "fake")
    assert world.executed == 1
    assert out["llm_calls"] == 3
    assert out["usd"] == 0.03
    receipt = receipt_from_solve(task, out)
    assert receipt.evidence["usd_held"] == 0.04


def test_failed_leaf_exception_carries_usage_accumulated_before_the_failure(monkeypatch, tmp_path):
    class FailingVerifierWorld(TwoAttemptWorld):
        def call(self, model, system, user, **kw):
            if system is sg.VERIFIER:
                raise llm.CallTimedOut("verifier timed out", attempts=1, usd_settled=0.0, usd_reserved=0.12)
            got = super().call(model, system, user, **kw)
            got.update(usd=0.03, attempts=1)
            return got

    FailingVerifierWorld(monkeypatch, tmp_path, [{}])
    task = {"id": "t", "site": SITE, "start_url": f"https://{SITE}/", "task": "What is the total?"}
    with pytest.raises(llm.CallTimedOut) as raised:
        sg.solve_script(task, "fake")
    assert raised.value.attempts == 2
    assert raised.value.usd_settled == 0.03
    assert raised.value.usd_reserved == 0.12


def test_leaf_deadline_accepts_a_float(monkeypatch, tmp_path):
    TwoAttemptWorld(monkeypatch, tmp_path, [{}])
    task = {"id": "t", "site": SITE, "start_url": f"https://{SITE}/", "task": "What is the total?"}
    out = sg.solve_script(task, "fake", deadline=time.monotonic() - 1)
    assert out.get("deadline_expired") is True, out


def test_leaf_deadline_callable_is_reevaluated(monkeypatch, tmp_path):
    world = TwoAttemptWorld(monkeypatch, tmp_path, [{}])
    current = [time.monotonic() + 30]
    original = world.call

    def refreshing_writer(model, system, user, **kw):
        got = original(model, system, user, **kw)
        if system is not sg.VERIFIER:
            current[0] = time.monotonic() - 1
        return got

    monkeypatch.setattr(sg.llm, "call", refreshing_writer)
    task = {"id": "t", "site": SITE, "start_url": f"https://{SITE}/", "task": "What is the total?"}
    out = sg.solve_script(task, "fake", deadline=lambda: current[0])
    assert out.get("deadline_expired") is True, out
    assert any("deadline passed" in err for err in out["errors"])


def test_structured_record_numeric_precision_is_whole_value_only():
    why = validate_records_grounding(
        [{"quantity": "1"}], "", page_url="https://site.test/page",
        network_json=[{"url": "https://site.test/api", "status": 200, "json": {"quantity": 1e-5}}],
        schema={"fields": ["quantity"]})
    assert why and "not grounded" in why


def test_numeric_schema_coercion_uses_value_integrality_not_decimal_spelling():
    rows = [{"n": "1e-5"}, {"n": "1e3"}, {"n": "2.50"}, {"n": "-0.5"}]
    coerce_records_schema_types(rows, {"properties": {"n": {"type": "number"}}})
    assert rows[0]["n"] == 1e-5 and isinstance(rows[0]["n"], float)
    assert rows[1]["n"] == 1000 and isinstance(rows[1]["n"], int)
    assert rows[2]["n"] == 2.5 and isinstance(rows[2]["n"], float)
    assert rows[3]["n"] == -0.5 and isinstance(rows[3]["n"], float)


def test_currency_codes_symbols_and_unspecified_dollar_grounding():
    page_url = "https://site.test/page"
    assert not value_grounded("USD 12", page_text_folded="CAD $12", page_url=page_url)[0]
    assert value_grounded("CAD 12", page_text_folded="CAD $12", page_url=page_url)[0]
    assert value_grounded("$12.00", page_text_folded="Price: $12.00 USD", page_url=page_url)[0]
    assert not value_grounded("$12.00", page_text_folded="Price: 12.00 EUR", page_url=page_url)[0]
    assert value_grounded("EUR 12", page_text_folded="Price: €12", page_url=page_url)[0]
    assert value_grounded("GBP 12", page_text_folded="Price: £12", page_url=page_url)[0]
    assert not value_grounded("EUR 12", page_text_folded="Price: £12", page_url=page_url)[0]


def test_href_claimed_fragments_are_exact_and_relative_references_resolve():
    links = [["db", "https://a.test/db#yes"], ["page", "https://a.test/db?p=2"], ["frag", "https://a.test/db#x"]]
    common = {"final_links": links, "page_url": "https://a.test/db", "allowed_host": "a.test"}
    assert value_grounded("https://a.test/db#yes", **common)[0]
    assert not value_grounded("https://a.test/db#no", **common)[0]
    assert value_grounded("https://a.test/db", **common)[0]  # no claimed fragment: the href fragment is incidental
    assert value_grounded("?p=2", **common)[0]
    assert value_grounded("#x", **common)[0]


def test_verifier_replacements_use_strict_numeric_and_url_grounding():
    res = {"answer": "1e-5", "final_text": "rate 1e-5", "final_url": "https://site.test/page",
           "final_links": [], "downloads": []}
    sg.apply_quote(res, {"answer_span": "1"})
    assert res["answer"] == "1e-5"

    res = {"answer": "/sku/AB", "final_text": "sku", "final_url": "https://site.test/page",
           "final_links": [["SKU", "https://site.test/sku/AB"]], "downloads": []}
    sg.apply_quote(res, {"answer_span": "/sku/ab"})
    assert res["answer"] == "/sku/AB"


def test_boolean_object_fields_require_a_schema_and_literal_page_token():
    import atlas.contract as c
    spec = c.StepSpec.from_task({"task": "Is it in stock?",
                                 "output_schema": {"properties": {"in_stock": {"type": "boolean"}}}})
    res = {"answer": {"in_stock": True}, "final_url": "https://site.test/", "final_text": "In stock: true",
           "final_links": []}
    assert sg.grounding(res, "site.test", spec) is None
    res["final_text"] = "in stock"
    assert sg.grounding(res, "site.test", spec)
    res["final_text"] = "stock true"  # a token not bound to the field's own label
    assert sg.grounding(res, "site.test", spec)
    res["answer"] = {"in_stock": False}
    res["final_text"] = "In stock\tno"
    assert sg.grounding(res, "site.test", spec) is None


def test_boolean_object_field_is_bound_to_its_own_label_value_pair():
    import atlas.contract as c
    schema = {"properties": {"delivery": {"type": "boolean"}, "returns": {"type": "boolean"}}}
    spec = c.StepSpec.from_task({"task": "Delivery?", "output_schema": schema})

    def res(answer, text, **extra):
        return {"answer": answer, "final_url": "https://site.test/", "final_text": text, "final_links": [], **extra}

    # `yes` belongs to Returns, not Delivery
    assert sg.grounding(res({"delivery": True}, "Delivery: no Returns: yes"), "site.test", spec)
    assert sg.grounding(res({"delivery": "yes"}, "Delivery: no Returns: yes"), "site.test", spec)
    assert sg.grounding(res({"delivery": False}, "Delivery: no Returns: yes"), "site.test", spec) is None
    assert sg.grounding(res({"returns": True}, "Delivery: no Returns: yes"), "site.test", spec) is None
    # definition list (label line, value line) and table column header
    assert sg.grounding(res({"delivery": True}, "Delivery\nyes\nReturns\nno"), "site.test", spec) is None
    assert sg.grounding(res({"returns": True}, "Delivery\nyes\nReturns\nno"), "site.test", spec)
    table = "Item\tDelivery\tReturns\nWidget\tno\tyes"
    assert sg.grounding(res({"delivery": False}, table), "site.test", spec) is None
    assert sg.grounding(res({"delivery": True}, table), "site.test", spec)
    # conflicting bound values reject
    assert sg.grounding(res({"delivery": True}, "Delivery: yes\nDelivery: no"), "site.test", spec)
    # an unbound token anywhere never grounds
    assert sg.grounding(res({"delivery": True}, "Fast delivery. Yes, really."), "site.test", spec)
    # a control labelled with the field
    controls = [{"label": "Delivery", "checked": True}, {"label": "Returns", "checked": False}]
    assert sg.grounding(res({"delivery": True}, "Options", final_control_states=controls), "site.test",
                        spec) is None
    assert sg.grounding(res({"returns": True}, "Options", final_control_states=controls), "site.test", spec)


def test_unspecified_dollar_evidence_never_proves_a_specific_dollar_code():
    page_url = "https://site.test/page"
    assert not value_grounded("USD 12", page_text_folded="Price: $12", page_url=page_url)[0]
    assert not value_grounded("CAD 12", page_text_folded="Price: $12", page_url=page_url)[0]
    assert value_grounded("$12", page_text_folded="Price: USD 12", page_url=page_url)[0]
    assert value_grounded("$12", page_text_folded="Price: $12 USD", page_url=page_url)[0]


def test_visible_url_claims_match_complete_case_preserving_tokens():
    assert not value_grounded("#man", page_text_folded="See https://site.test/docs#Manual",
                              page_url="https://site.test/docs")[0]
    assert value_grounded("#man", page_text_folded="See https://site.test/docs#man",
                          page_url="https://site.test/docs")[0]
    assert not value_grounded("?p=2", page_text_folded="Open /list?p=20 now",
                              page_url="https://site.test/list")[0]
    assert value_grounded("?p=2", page_text_folded="Open /list?p=2 now",
                          page_url="https://site.test/list")[0]
    assert value_grounded("?p=2", page_text_folded="Open (/list?p=2).",
                          page_url="https://site.test/list")[0]


def test_verifier_url_replacement_cannot_clip_a_longer_displayed_url():
    res = {"answer": "https://site.test/docs", "final_text": "See https://site.test/docs#Manual",
           "final_url": "https://site.test/docs", "final_links": [], "downloads": []}
    sg.apply_quote(res, {"answer_span": "#man"})
    assert res["answer"] == "https://site.test/docs"

    res = {"answer": "/list", "final_text": "Open /list?p=20", "final_url": "https://site.test/list",
           "final_links": [], "downloads": []}
    sg.apply_quote(res, {"answer_span": "?p=2"})
    assert res["answer"] == "/list"


def test_verifier_url_replacement_preserves_raw_path_query_and_fragment_case():
    res = {"answer": "manual", "final_text": "See https://site.test/Docs?Tab=Manual#Install",
           "final_url": "https://site.test/start", "final_links": [], "downloads": []}
    sg.apply_quote(res, {"answer_span": "/docs?tab=manual#install"})
    assert res["answer"] == "manual"

    sg.apply_quote(res, {"answer_span": "/Docs?Tab=Manual#Install"})
    assert res["answer"] == "/Docs?Tab=Manual#Install"


def test_record_boolean_strings_require_standalone_evidence_tokens():
    schema = {"fields": ["applied"], "field_types": {"applied": "boolean"}}
    why = validate_records_grounding([{"applied": "no"}], "Nobody applied", schema=schema)
    assert why and "not grounded" in why
    assert validate_records_grounding([{"applied": "no"}], "Applied: no", schema=schema) is None
    why = validate_records_grounding([{"applied": "no"}], "Applicants: no", schema=schema)
    assert why and "not grounded" in why
