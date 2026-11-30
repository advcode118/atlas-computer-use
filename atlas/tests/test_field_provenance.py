"""Exact extraction-provenance grounding, fallback mode, identity binding, and receipt telemetry."""
import pytest

from atlas import scriptgen as sg
from atlas.contract import StepSpec, receipt_from_solve


def ent(raw, idx=0, excerpt="Alpha row Alpha detail", kind="text", url="https://s.test/List#Top"):
    entry = {
        "raw": raw,
        "kind": kind,
        "url": url,
        "title": "Alpha List",
        "locator": "li:nth-of-type(1)",
        "record_excerpt": excerpt,
    }
    if idx is not None:
        entry["record_index"] = idx
    return entry


def recres(rows, provenance, extra=None):
    res = {
        "answer": rows,
        "final_url": "https://s.test/List#Top",
        "final_text": " ".join(str(entry.get("raw", "")) for entry in provenance),
        "provenance": provenance,
    }
    if extra:
        res.update(extra)
    return res


def test_read_list_style_records_ground_in_provenance_mode():
    res = recres([{"name": "Alpha", "price": "12"}], [ent("Alpha"), ent("12")], {"final_text": ""})
    assert sg.grounding(res, "s.test") is None
    assert res["grounding_mode"] == "provenance"


def test_mixing_record_two_field_into_record_one_is_rejected():
    provenance = [
        ent("Alpha", 0), ent("12", 0),
        ent("Beta", 1, "Beta row"), ent("13", 1, "Beta row"),
    ]
    res = recres([{"name": "Alpha", "price": "13"}], provenance)
    assert "different record containers" in sg.grounding(res, "s.test")


def test_sidebar_different_container_rejected_for_record():
    provenance = [ent("Alpha", 0), ent("12", None, "sidebar")]
    res = recres([{"name": "Alpha", "price": "12"}], provenance)
    assert "different record containers" in sg.grounding(res, "s.test")


def test_currency_cad_raw_does_not_ground_usd_answer():
    res = recres([{"price": "USD 12"}], [ent("CAD $12")])
    assert "not grounded" in sg.grounding(res, "s.test")


def test_url_case_and_fragment_preserved():
    provenance = [ent("https://s.test/Case#Frag", kind="href")]
    ok = recres([{"url": "https://s.test/Case#Frag"}], provenance)
    assert sg.grounding(ok, "s.test") is None
    bad = recres([{"url": "https://s.test/case#frag"}], provenance)
    assert "not grounded" in sg.grounding(bad, "s.test")


def test_boolean_yes_accepted_nobody_rejected():
    spec = StepSpec("x", "s.test", "https://s.test/", task_kind="extract_records",
                    output_schema={"in_stock": "boolean"})
    ok = recres([{"in_stock": True}], [ent("yes")])
    assert sg.grounding(ok, "s.test", spec) is None
    bad = recres([{"in_stock": True}], [ent("Nobody")])
    assert sg.grounding(bad, "s.test", spec) is not None


def test_mixed_provenance_and_page_fallback_is_fallback_mode():
    res = recres([{"name": "Alpha", "price": "12"}], [ent("Alpha")], {"final_text": "12"})
    assert sg.grounding(res, "s.test") is None
    assert res["grounding_mode"] == "fallback"


def test_exact_provenance_on_wrong_host_is_rejected():
    res = recres([{"name": "Alpha"}], [ent("Alpha", url="https://evil.test/")], {"final_text": "Alpha"})
    assert "off the allowed host" in sg.grounding(res, "s.test")


def test_truncation_falls_back():
    res = recres([{"name": "Alpha"}], [ent("Alpha")], {"provenance_truncated": True})
    assert sg.grounding(res, "s.test") is None
    assert res["grounding_mode"] == "fallback"


def test_fallback_without_helpers_still_works():
    res = {"answer": "Manual value", "final_url": "https://s.test/", "final_text": "Manual value"}
    assert sg.grounding(res, "s.test") is None
    assert res["grounding_mode"] == "fallback"


def test_verifier_input_contains_exact_provenance():
    res = recres([{"name": "Alpha"}], [ent("Alpha")])
    assert sg.grounding(res, "s.test") is None
    text = sg.observe_text(res)
    assert "Exact extraction provenance" in text
    assert "Alpha" in text and "locator" in text
    assert "Grounding notes" not in text


def test_identity_slot_absent_from_record_excerpt_rejected():
    res = recres([{"name": "Alpha"}], [ent("Alpha")])
    assert sg.grounding(res, "s.test", params={"entity": "Missing Person"}) is not None
    res = recres([{"name": "Alpha"}], [ent("Alpha")])
    assert sg.grounding(res, "s.test", params={"entity": "Alpha"}) is None


def test_scalar_boolean_provenance():
    provenance = [ent("yes", idx=None, url="https://s.test/")]
    ok = {"answer": True, "final_url": "https://s.test/", "final_text": "", "provenance": provenance}
    assert sg.grounding(ok, "s.test") is None
    assert ok["grounding_mode"] == "provenance"
    bad = {**ok, "provenance": [ent("Nobody", idx=None, url="https://s.test/")]}
    assert sg.grounding(bad, "s.test") is not None


def test_verifier_quote_rewrite_downgrades_to_fallback():
    res = recres([{"name": "Alpha"}], [ent("Alpha")])
    assert sg.grounding(res, "s.test") is None
    res["answer"] = "Alpha"
    res["final_text"] = "Alpha."
    sg.apply_quote(res, {"verdict": "pass", "answer_span": "Alpha."})
    assert res["answer"] == "Alpha."
    assert res["grounding_mode"] == "fallback"
    assert "provenance_evidence" not in res


def test_runtime_provenance_cap_sets_truncation_flag():
    from atlas import rt

    class Page:
        url = "https://s.test/"

        def title(self):
            return "T"

    page = Page()
    record, finish = rt._make_provenance_runtime(page)
    for index in range(rt.PROVENANCE_MAX_ENTRIES + 1):
        record(page, str(index), str(index), "text")
    rows, truncated = finish()
    assert len(rows) == rt.PROVENANCE_MAX_ENTRIES
    assert truncated is True


def test_receipt_carries_grounding_mode():
    spec = StepSpec("x", "s.test", "https://s.test/")
    out = {"answer": "Alpha", "ok_run": True, "verified": True, "grounding_mode": "provenance"}
    assert receipt_from_solve(spec, out, "s.test").evidence["grounding_mode"] == "provenance"
    out["grounding_mode"] = "fallback"
    assert receipt_from_solve(spec, out, "s.test").evidence["grounding_mode"] == "fallback"


def test_guard_blocks_provenance_internals():
    with pytest.raises(sg.GuardError):
        sg.guard("def run(page):\n    return _PROVENANCE")
