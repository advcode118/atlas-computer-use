"""Wave-3 contract regressions for provenance, schema types, filenames and receipt export bounds."""
import json
import time

from atlas import contract
from atlas.contract import ExecutionReceipt, receipt_from_solve, validate_output_contract, validate_value_grounding


def _solve_out(last_run, answer="done"):
    return {"answer": answer, "verified": True, "ok_run": True, "shots": 1, "errors": [],
            "last_run": last_run}


def test_contract_redirect_predecessor_requires_this_terminal_commit_not_prior_same_url_commit():
    home = "https://boost.org/home"
    old = "https://boost.org/old"
    terminal_204 = {"url": home, "status": 204, "redirect_from": old, "redirect_chain": [old, home]}
    out = _solve_out({
        "final_url": home,
        "visited_urls": [home],
        "document_responses": [
            {"url": home, "status": 200},
            {"url": old, "status": 301, "redirect_to": home},
            terminal_204,
        ],
        "final_document_response": dict(terminal_204),
    })

    receipt = receipt_from_solve({"task": "Extract", "site": "boost.org"}, out)

    assert receipt.evidence["visited_urls"] == [home]


def test_contract_committed_redirect_chain_still_promotes_ordered_predecessor():
    old = "https://boost.org/old"
    home = "https://boost.org/home"
    item = "https://boost.org/item"
    out = _solve_out({
        "final_url": item,
        "visited_urls": [home, item],
        "document_responses": [
            {"url": old, "status": 301, "redirect_to": home},
            {"url": home, "status": 200},
            {"url": item, "status": 200},
        ],
        "final_document_response": {"url": item, "status": 200},
    })

    receipt = receipt_from_solve({"task": "Extract", "site": "boost.org"}, out)

    assert receipt.evidence["visited_urls"] == [old, home, item]


def test_operator_allowed_hosts_are_strict_upper_bound_not_union_with_allowed_hosts():
    final = "https://example.com/final"
    www_predecessor = "https://www.example.com/old"
    out = _solve_out({
        "final_url": final,
        "visited_urls": [final],
        "document_responses": [
            {"url": www_predecessor, "status": 301, "redirect_to": final},
            {"url": final, "status": 200},
        ],
        "final_document_response": {"url": final, "status": 200},
    })
    spec = {"task": "Extract", "site": "example.com",
            "operator_allowed_hosts": ("example.com",), "allowed_hosts": ("www.example.com",)}

    receipt = receipt_from_solve(spec, out)

    assert receipt.evidence["visited_urls"] == [final]
    assert www_predecessor not in receipt.evidence["visited_urls"]


def test_operator_and_task_host_intersection_still_allows_hosts_matching_both():
    final = "https://www.example.com/final"
    predecessor = "https://www.example.com/old"
    out = _solve_out({
        "final_url": final,
        "visited_urls": [final],
        "document_responses": [
            {"url": predecessor, "status": 301, "redirect_to": final},
            {"url": final, "status": 200},
        ],
        "final_document_response": {"url": final, "status": 200},
    })
    spec = {"task": "Extract", "site": "example.com",
            "operator_allowed_hosts": ("*.example.com",), "allowed_hosts": ("www.example.com",)}

    receipt = receipt_from_solve(spec, out)

    assert receipt.evidence["visited_urls"] == [predecessor, final]


def test_receipt_retains_untruncated_internal_raw_final_text_but_public_export_is_capped():
    capture = "x" * 52528
    out = _solve_out({"final_url": "https://example.test/page", "final_text": capture, "requests": []}, answer="x")

    receipt = receipt_from_solve({"task": "Extract", "site": "example.test"}, out)

    assert len(receipt["final_text"]) <= contract.FINAL_TEXT_EXPORT_CHARS
    assert len(receipt["_raw_final_text"]) == 52528
    assert "_raw_final_text" not in receipt.to_dict()
    assert "_raw_final_text" not in receipt.to_public_dict()
    json.dumps(receipt.to_public_dict())
    internal = receipt.to_internal_dict()
    assert len(internal["_raw_final_text"]) == 52528
    assert ExecutionReceipt.from_dict(internal)["_raw_final_text"] == capture


def test_overclassified_scalars_never_evict_unsampled_visible_head_scalars_and_defer_missing_windows():
    values = [f"V{i:04d}_TOKEN" for i in range(720)]
    visible = [value for index, value in enumerate(values[:719]) if index != 500]
    prefix = "\n".join(visible)
    pad = contract.FINAL_TEXT_EXPORT_CHARS - len(prefix) - 1 - len(values[500])
    head = prefix + "\n" + ("x" * pad) + values[500]
    assert len(head) == contract.FINAL_TEXT_EXPORT_CHARS
    final_text = head + "\n" + values[719] + "\n" + ("z" * 1000)
    answer = [{"value": value} for value in values]
    deferred = []

    started = time.perf_counter()
    exported = contract._final_text_with_answer_provenance(answer, final_text, "", deferred_out=deferred)
    elapsed = time.perf_counter() - started

    assert elapsed < 0.1
    assert len(exported) <= contract.FINAL_TEXT_EXPORT_CHARS
    assert all(value in exported for value in values[:719])
    assert values[719] not in exported
    assert any(row["value"] == values[719] and values[719] in row["excerpt"] for row in deferred)

    out = _solve_out({"final_url": "https://example.test/table", "final_text": final_text, "requests": []}, answer=answer)
    receipt = receipt_from_solve({"task": "Extract", "site": "example.test"}, out)
    assert values[500] in receipt.final_text
    assert any(values[719] in str(entry.get("quote") or "")
             for entry in receipt.evidence.get("evidence", []) if isinstance(entry, dict))


def test_output_schema_rejects_bare_string_for_field_types_array_declaration():
    schema = {"fields": ["new_libraries"], "field_types": {"new_libraries": "array"}}

    why = validate_output_contract({"new_libraries": "URL"}, schema)

    assert why == "field 'new_libraries' must be a list/array, got str"
    assert validate_output_contract({"new_libraries": ["URL"]}, schema) is None


def test_output_schema_rejects_bare_string_for_json_schema_array_property():
    schema = {"type": "object", "required": ["new_libraries"],
              "properties": {"new_libraries": {"type": "array", "items": {"type": "string"}}}}

    why = validate_output_contract({"new_libraries": "URL"}, schema)

    assert why == "field 'new_libraries' must be a list/array, got str"
    assert validate_output_contract({"new_libraries": ["URL"]}, schema) is None


def test_filename_grounding_accepts_exact_url_decoded_basename_hidden_by_apache_truncation():
    page_text = "bc_with_common_bc..> 2002-04-27 12:00"
    links = [["bc_with_common_bc..>", "bc_with_common_bc.tar.bz2"]]

    grounded, note = validate_value_grounding(
        "bc_with_common_bc.tar.bz2", page_text, links, page_url="https://archive.apache.test/dist/")

    assert grounded is True
    assert note and "URL-decoded basename" in note
    invented, invented_note = validate_value_grounding(
        "invented-file.tar.bz2", page_text, links, page_url="https://archive.apache.test/dist/")
    assert invented is False and invented_note is None


def test_filename_grounding_decodes_percent_encoded_same_page_link_basename():
    grounded, _note = validate_value_grounding(
        "busybox-99.tar.bz2", "busybox%2D99.tar..>", [["busybox%2D99.tar..>", "busybox%2D99.tar.bz2"]],
        page_url="https://www.busybox.net/downloads/")

    assert grounded is True


def test_fixed_width_answer_provenance_preserves_edge_whitespace_and_marks_omission():
    line = "             10L/28R    14511   "
    final_text = ("x" * contract.FINAL_TEXT_EXPORT_CHARS) + "\n" + line + "\n"

    exported = contract._final_text_with_answer_provenance({"raw_line": line}, final_text, "")

    assert line in exported
    assert "[... page text omitted ...]" in exported
