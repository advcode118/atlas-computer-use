"""Regression tests for the round-11 leaf/runtime safety and recall review."""
import pytest

from atlas import compiled, contract, rt
from atlas import scriptgen as sg


def test_crash_attempt_log_policy_helpers():
    assert rt is not None  # keep this module in the offline import surface
    from atlas import runtime
    assert runtime._crash_attempt_provably_read_only({"requests": [["GET", "https://x/", True]]})
    assert not runtime._crash_attempt_provably_read_only({"requests": [["POST", "https://x/", True]]})
    assert not runtime._crash_attempt_provably_read_only({"requests_lost": True})
    assert not runtime._crash_attempt_provably_read_only({})


def test_verifier_boolean_replacement_must_bind_to_its_own_field():
    schema = {"type": "object", "properties": {"delivery": {"type": "boolean"}}, "required": ["delivery"]}
    res = {"answer": {"delivery": "no"}, "final_text": "Delivery: no\nReturns: yes",
           "full_text": "Delivery: no\nReturns: yes", "final_links": []}
    why = sg.apply_quote(res, {"answer_fields": {"delivery": "yes"}}, schema)
    assert why and "delivery" in why and "not bound" in why

    res = {"answer": {"delivery": "no"}, "final_text": "Delivery: yes\nReturns: no",
           "full_text": "Delivery: yes\nReturns: no", "final_links": []}
    assert sg.apply_quote(res, {"answer_fields": {"delivery": "yes"}}, schema) is None
    assert res["answer"] == {"delivery": True}


class _EvidencePage:
    url = "https://shop.test/sku/AB"

    def evaluate(self, js, arg=None):
        if js == rt.PAGE_TEXT_JS:
            return {"headings": [], "text": "Link /sku/AB", "all_text": "Link /sku/AB"}
        return False


def test_rt_evidence_stores_the_observed_url_token_case(monkeypatch):
    monkeypatch.setenv("ATLAS_ALLOWED_HOST", "shop.test")
    page = _EvidencePage()
    record, _compute, finish = rt._make_evidence_runtime(page, {"value": 1})
    record(page, "sku link", "https://shop.test/sku/AB")
    items, _ = finish()
    assert items[0]["quote"] == "/sku/AB"
    with pytest.raises(ValueError, match="EVIDENCE_NOT_ON_PAGE"):
        record(page, "wrong case", "/sku/ab")


def test_compiled_primary_heading_excludes_hidden_subtrees_and_css_is_uncertain(monkeypatch):
    for html in ('<div hidden><h1>Alice</h1></div><p>x</p>',
                 '<div style="display:none"><h1>Alice</h1></div><p>x</p>',
                 '<div aria-hidden="true"><h1>Alice</h1></div><p>x</p>',
                 '<template><h1>Alice</h1></template><p>x</p>'):
        assert compiled.primary_heading(compiled.parse(html)) == ""
    assert compiled.primary_heading(compiled.parse('<h1>Alice</h1><p>x</p>')) == "Alice"

    html = '<link rel="stylesheet" href="x.css"><h1>Alice</h1><p>£1.00</p>'
    monkeypatch.setattr(compiled, "fetch", lambda url, timeout=15.0: (html, url, 200))
    entry, why = compiled.build("def run(page, params):\n    return '£1.00'\n", "https://x.test/", "£1.00")
    assert entry is None and "visibility" in why


def test_top_level_contract_type_and_empty_strict_object():
    schema = {"type": "object", "properties": {"delivery": {"type": "boolean"}}, "required": ["delivery"]}
    assert "must be an object" in contract.validate_output_keys("no", schema)
    assert contract.validate_output_keys({"delivery": True}, schema) is None
    strict = {"type": "object", "properties": {}, "additionalProperties": False}
    assert "unexpected key" in contract.validate_output_keys({"anything": 1}, strict)
    assert contract.validate_output_keys({}, strict) is None
    assert "must be an array" in contract.validate_output_keys("no", {"type": "array", "items": {"type": "object"}})


def test_attribute_excerpt_uses_observed_raw_value_and_cap_counts_only_emitted():
    snap = {"url": "https://example.test/page-1", "title": "", "text": "",
            "attributes": ["https://example.test/sku/AB"], "attribute_details": [], "links": [], "truncated": False}
    rows = contract.answer_page_evidence_excerpts(
        "/sku/AB", {"final_url": "https://example.test/final", "final_text": "", "full_text": "",
                    "final_links": [], "page_snapshots": [snap]}, allowed_host="example.test")
    assert rows and rows[0]["excerpt"] == "https://example.test/sku/AB"

    snapshots = [dict(snap, url=f"https://example.test/page-{i}", text=f"value-{i}") for i in range(1, 4)]
    run = {"final_url": "https://example.test/final", "final_text": "final-only", "full_text": "",
           "final_links": [], "page_snapshots": snapshots}
    rows = contract.answer_page_evidence_excerpts(["final-only", "value-1", "value-2"], run,
                                                  allowed_host="example.test", limit=2)
    assert [r["url"] for r in rows] == ["https://example.test/page-1", "https://example.test/page-2"]


def test_url_slot_mapping_requires_a_recorded_mapping_and_inference_keeps_real_mapping():
    hit = {"key": "price", "slots": {"price": "£20"}, "fixed": {},
           "answer_sig": {"_final_url": "https://shop.test/books?max=20"}}
    res = {"answer": "7", "final_url": "https://shop.test/books?max=20&page_size=50",
           "final_title": "Books", "final_primary_heading": "Books", "final_text": "Books\n7 books"}
    assert sg.shape_target_refusal("How many books cost under £50?", res, hit, {"price": "£50"})

    code = 'def run(page, params):\n    url = "https://shop.test/books?max=" + str(params["price"])\n    goto(page, url)\n'
    assert sg.infer_url_slot_map(code, {"price": "£20"}, "https://shop.test/books?max=20") == {
        "price": {"query": ["max"], "path": [], "fragment": []}}


def test_listing_identity_is_row_local_and_detail_heading_still_passes():
    hit = {"key": "person", "slots": {"person": "alice"}, "fixed": {}, "answer_sig": {}}
    base = {"answer": "1980", "final_url": "https://people.test/search",
            "final_title": "Search results for Alice", "final_primary_heading": "Search results for Alice"}
    brian = dict(base, final_text="Search results for Alice\nBrian born 1980",
                 full_text="Search results for Alice\nBrian born 1980")
    assert sg.shape_target_refusal("When was alice born?", brian, hit, {"person": "alice"})
    alice_row = dict(base, final_text="Search results for Alice\nAlice born 1980",
                     full_text="Search results for Alice\nAlice born 1980",
                     final_row_texts=["Alice born 1980"])
    assert sg.shape_target_refusal("When was alice born?", alice_row, hit, {"person": "alice"}) is None
    detail = dict(base, final_title="Alice profile", final_primary_heading="Alice profile",
                  final_text="Alice profile\nBorn 1980", full_text="Alice profile\nBorn 1980")
    assert sg.shape_target_refusal("When was alice born?", detail, hit, {"person": "alice"}) is None


def test_static_url_prefix_recall_and_whole_slot_literal_precision():
    prefix = 'def run(page, params):\n    return "https://site/doc-" + str(params["n"])\n'
    assert sg.slot_literals(prefix, {"n": "doc 8"}) == []
    hard = 'def run(page, params):\n    return "https://site/doc-8"\n'
    assert sg.slot_literals(hard, {"n": "8"}) == ["https://site/doc-8"]

def test_verifier_scalar_replacement_stays_on_the_same_labelled_field():
    schema = {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}
    res = {"answer": {"name": "Alice"}, "final_text": "Name: Alice\nSeller: Bob",
           "full_text": "Name: Alice\nSeller: Bob", "final_links": []}
    why = sg.apply_quote(res, {"answer_fields": {"name": "Bob"}}, schema)
    assert why and "name" in why
    res = {"answer": {"name": "Alice"}, "final_text": "Name: Bob\nSeller: Carol",
           "full_text": "Name: Bob\nSeller: Carol", "final_links": []}
    assert sg.apply_quote(res, {"answer_fields": {"name": "Bob"}}, schema) is None
    assert res["answer"] == {"name": "Bob"}

def test_compiled_replay_with_uncertain_visibility_refuses_zero_call(monkeypatch):
    html = '<style>.x{display:none}</style><h1>Alice</h1><p>£1.00</p>'
    monkeypatch.setattr(compiled, "fetch", lambda url, timeout=15.0: (html, url, 200))
    entry = {"url": "https://x.test/", "selector": {"steps": [["tag", "p", 0]]}, "answer": "£1.00"}
    res = compiled.replay(entry)
    assert res["answer"] is None and "visibility" in res["error"]

