"""Grader-visible page evidence exports for multi-page extractions."""
import json

from atlas import contract
from atlas.triager.models import receipt_public_dict


def _snapshot(host, page, text):
    return {"url": f"https://{host}/catalogue/page-{page}", "title": f"Page {page}", "text": text,
            "attributes": [], "attribute_details": [], "links": [], "truncated": False}


def _receipt_for(answer, snapshots, final_text="page four only Page-four-value"):
    out = {"answer": answer, "ok_run": True, "verified": True, "shots": 1, "errors": [], "requests": [],
           "last_run": {"answer": answer, "final_url": "https://example.test/catalogue/page-4",
                        "final_title": "Page 4", "final_text": final_text, "full_text": "",
                        "final_links": [], "requests": [], "page_snapshots": snapshots,
                        "visited_urls": [s["url"] for s in snapshots]}}
    return contract.receipt_from_solve(
        {"task": "Extract the catalogue", "site": "example.test", "id": "extract",
         "task_kind": "extract_records"}, out)


def test_four_page_extraction_exports_a_page_one_grounding_excerpt():
    snapshots = [_snapshot("example.test", i, f"page {i} rows Page-{i}-value") for i in range(1, 5)]
    answer = [{"title": f"Page-{i}-value"} for i in range(1, 5)]

    receipt = _receipt_for(answer, snapshots)

    entries = [e for e in receipt.evidence["evidence"] if e.get("label") == "page excerpt"]
    by_url = {e["url"]: e["quote"] for e in entries}
    page1 = "https://example.test/catalogue/page-1"
    assert page1 in by_url and "Page-1-value" in by_url[page1]
    assert len(by_url[page1]) <= contract.PAGE_EVIDENCE_EXCERPT_MAX_CHARS

    public = receipt_public_dict(receipt)
    blob = json.dumps(public["evidence"], ensure_ascii=False)
    assert "Page-1-value" in blob and page1 in blob
    assert any("Page-1-value" in row.get("quote", "") for row in public["evidence"]["evidence"])


def test_page_evidence_export_is_same_host_bounded_and_never_network_only():
    snapshots = [_snapshot("example.test", 1, "same host value"),
                 _snapshot("evil.test", 2, "offsite secret value")]
    answer = [{"title": "same host value"}, {"title": "offsite secret value"}, {"title": "network-only-value"}]
    receipt = _receipt_for(answer, snapshots)
    quotes = [e.get("quote", "") for e in receipt.evidence.get("evidence", [])]

    assert any("same host value" in q for q in quotes)
    assert not any("offsite secret value" in q for q in quotes)
    assert not any("network-only-value" in q for q in quotes)
    assert len(quotes) <= contract.PAGE_EVIDENCE_EXCERPT_MAX_ITEMS
    assert all(len(q) <= contract.PAGE_EVIDENCE_EXCERPT_MAX_CHARS for q in quotes)
