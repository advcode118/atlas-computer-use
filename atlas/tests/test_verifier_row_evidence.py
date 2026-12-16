"""Offline tests for compact row/field evidence in verifier inputs."""

import hashlib
import json

from atlas import scriptgen as sg


def llm_payload(payload):
    return {"json": payload, "text": json.dumps(payload), "usd": 0.0, "latency_s": 0.0}


def base_res(answer, final_text, **overrides):
    res = {
        "answer": answer,
        "error": None,
        "final_url": "https://download.osgeo.test/geos/",
        "final_title": "Index of /geos",
        "final_text": final_text,
        "full_text": "",
        "final_links": [],
        "requests": [],
        "evidence": [],
        "downloads": [],
    }
    res.update(overrides)
    return res


def extract_records_task(text="Extract the geos 3.8 through 3.11 release rows"):
    return {
        "task": text,
        "site": "download.osgeo.test",
        "start_url": "https://download.osgeo.test/geos/",
        "id": "geos-rows",
        "task_kind": "extract_records",
        "output_schema": {"fields": ["filename", "modified", "size"]},
    }


def geos_rows():
    return [
        {"filename": "geos-3.8.0.tar.bz2", "modified": "2020-06-01 15:13", "size": "1.1M"},
        {"filename": "geos-3.9.0.tar.bz2", "modified": "2021-07-01 15:13", "size": "1.4M"},
        {"filename": "geos-3.10.0.tar.bz2", "modified": "2022-07-01 15:13", "size": "1.6M"},
        {"filename": "geos-3.11.0.tar.bz2", "modified": "2023-07-01 15:13", "size": "1.8M"},
    ]


def row_line(row):
    return f"{row['filename']} {row['modified']} {row['size']}"


def long_listing(rows):
    parts = ["Index of /geos\n", "Name Last modified Size\n", "Parent Directory\n"]
    for row in rows:
        parts.append("ordinary filler directory row neutral\n" * 220)
        parts.append(row_line(row) + "\n")
    parts.append("trailing unrelated filler row\n" * 220)
    return "".join(parts)


def capture_verify(monkeypatch):
    prompts = []

    def fake_llm(model, system, user, **kw):
        assert system == sg.VERIFIER
        prompts.append(user)
        return llm_payload({"verdict": "pass", "answer_span": "", "reason": "", "next": ""})

    monkeypatch.setattr(sg, "_llm", fake_llm)
    return prompts


def test_deep_listing_rows_are_complete_compact_and_sent_to_verifier(monkeypatch):
    rows = geos_rows()
    page = long_listing(rows)
    assert page.index("geos-3.10.0.tar.bz2") > 12000
    res = base_res(rows, page)
    task = extract_records_task()

    legacy = sg.build_verifier_input(task, res, row_evidence=False)
    compact = sg.build_verifier_input(task, res, row_evidence=True)

    assert "Exact row evidence" in compact
    assert "[table header] Name Last modified Size" in compact
    for row in rows:
        assert row_line(row) in compact
    assert "Page text (headings first)" not in compact
    assert len(compact) < 6000, len(compact)  # conservative len/4 proxy for the 1,500-token target
    assert len(compact) < len(legacy)

    monkeypatch.setenv("ATLAS_VERIFY_ROW_EVIDENCE", "1")
    prompts = capture_verify(monkeypatch)
    verdict = sg._verify(task, res, "model", lambda *a: None, {"errors": []}, "test")
    assert verdict["verdict"] == "pass"
    assert prompts == [compact]


def test_dict_answer_uses_answer_local_dom_row_context():
    answer = {"title": "A Light in the Attic", "author": "Shel Silverstein", "price": "£51.77"}
    row = "A Light in the Attic Shel Silverstein £51.77"
    contexts = [{"row": row, "column": "", "sections": ["Book details"]}]
    cap = {
        "answer": dict(answer),
        "fields": [
            {"field": field, "value": value, "contexts": contexts}
            for field, value in answer.items()
        ],
    }
    page = ("Book details\n" + "filler\n" * 150 +
            "Title\nA Light in the Attic\nAuthor\nShel Silverstein\nPrice\n£51.77\n" +
            "filler\n" * 150)
    res = base_res(answer, page, final_url="https://shop.test/book", final_title="A Light in the Attic",
                   final_answer_contexts=cap)
    task = {
        "task": "Read the book title, author and price",
        "site": "shop.test",
        "start_url": "https://shop.test/book",
        "id": "book-fields",
        "task_kind": "extract_value",
    }

    compact = sg.build_verifier_input(task, res, row_evidence=True)

    assert "Exact row evidence" in compact
    assert "fields 'title', 'author', 'price'; answer-local DOM row" in compact
    assert row in compact
    assert "Page text (headings first)" not in compact
    assert len(compact) < 6000, len(compact)


def test_recorded_evidence_quote_can_cover_an_earlier_page_value():
    answer = [{"title": "Earlier-only catalogue value"}]
    res = base_res(
        answer,
        "Final page text without the earlier value\n",
        evidence=[{"label": "catalogue row", "quote": "Earlier-only catalogue value", "value": None,
                   "url": "https://download.osgeo.test/geos/catalogue", "label_verified": True}],
    )
    task = extract_records_task()
    task["output_schema"] = {"fields": ["title"]}

    compact = sg.build_verifier_input(task, res, row_evidence=True)

    assert "Exact row evidence" in compact
    assert "recorded evidence[0]" in compact
    assert "Earlier-only catalogue value" in compact
    assert "Row-evidence fallback" not in compact


def test_missing_value_falls_back_to_legacy_input_and_names_the_absent_value():
    rows = geos_rows()
    page = long_listing(rows)
    missing = dict(rows[-1])
    missing["modified"] = "2099-01-01 00:00"
    answer = rows[:-1] + [missing]
    res = base_res(answer, page)
    task = extract_records_task()

    legacy = sg.build_verifier_input(task, res, row_evidence=False)
    fallback = sg.build_verifier_input(task, res, row_evidence=True)

    assert fallback.startswith(legacy)
    assert "Page text (headings first)" in fallback
    assert "Row-evidence fallback" in fallback
    assert "not present verbatim in the captured final-page text or recorded evidence" in fallback
    assert "record 4 field 'modified' value '2099-01-01 00:00'" in fallback


def test_absence_downloads_computation_and_completeness_paths_are_legacy_even_when_enabled():
    rows = geos_rows()
    page = long_listing(rows)
    cases = []

    absence_task = {
        "task": "Does geos-9.0.0.tar.bz2 exist?", "site": "download.osgeo.test",
        "start_url": "https://download.osgeo.test/geos/", "id": "absence", "task_kind": "extract_value",
    }
    absence_res = base_res(
        {"found": False, "absent_target": "geos-9.0.0.tar.bz2", "evidence_span": "No such file"},
        "No such file\n",
    )
    cases.append((absence_task, absence_res))

    download_res = base_res(rows, page, downloads=[{"filename": "geos-3.8.0.tar.bz2", "extension": ".bz2",
                                                    "file_type": "zip", "content_type": "application/x-bzip2",
                                                    "size_bytes": 10, "sha256": "abc"}])
    cases.append((extract_records_task(), download_res))

    computation_res = base_res(
        "1",
        "Alpha $8\n",
        evidence=[{"label": "Alpha price", "quote": "Alpha $8", "value": 8,
                   "url": "https://download.osgeo.test/geos/", "label_verified": True}],
        computation={"op": "count", "evidence_indices": [0], "computed_value": 1, "formatted": "1",
                     "unit": "", "precision": 2},
    )
    cases.append(({"task": "Count Alpha rows", "site": "download.osgeo.test",
                   "start_url": "https://download.osgeo.test/geos/", "id": "count",
                   "task_kind": "extract_value"}, computation_res))

    cases.append((extract_records_task("Extract all rows from the complete listing"), base_res(rows, page)))

    for task, res in cases:
        assert sg.build_verifier_input(task, res, row_evidence=True) == sg.build_verifier_input(task, res, row_evidence=False)


def test_flag_off_legacy_input_is_byte_identical_pin(monkeypatch):
    res = {
        "answer": "42", "error": None, "final_url": "https://example.test/", "final_title": "Example",
        "final_text": "The answer is 42", "full_text": "", "final_links": [], "requests": [],
        "evidence": [], "downloads": [],
    }
    task = {"task": "Read the answer", "site": "example.test", "start_url": "https://example.test/", "id": "pin"}
    got = sg.build_verifier_input(task, res, row_evidence=False)
    assert hashlib.sha256(got.encode("utf-8")).hexdigest() == "eb1ed22bb0b1714d05968bf6ee5740267c145cc8d120bc355ef40b9840ac42a0"

    monkeypatch.delenv("ATLAS_VERIFY_ROW_EVIDENCE", raising=False)
    prompts = capture_verify(monkeypatch)
    sg._verify(task, res, "model", lambda *a: None, {"errors": []}, "test")
    assert prompts == [got]


def test_completeness_unchecked_compact_path_rejects_uncaptured_table_header():
    rows = geos_rows()
    page = long_listing(rows).replace("Name Last modified Size\n", "", 1)
    res = base_res(rows, page)
    task = extract_records_task()

    legacy = sg.build_verifier_input(task, res, row_evidence=False)
    fallback = sg.build_verifier_input(task, res, row_evidence=True)

    assert fallback.startswith(legacy)
    assert "table header row was not captured" in fallback
