import json
import threading
from pathlib import Path

import pytest

from atlas import rt
from atlas import scriptgen as sg
from atlas import store


RELEASES = "https://widgets.test/releases"
STATUS = "https://status.test/errors/rate-limited"


def _hit(slots, url):
    return {"key": "shape", "slots": dict(slots), "fixed": {},
            "answer_sig": {"_final_url": url, "_start_url": url, "fix": {}}}


def _res(answer, url, *, rows=(), cap=None, title="Documentation", text="Documentation"):
    out = {"answer": answer, "final_url": url, "final_title": title, "final_primary_heading": title,
           "final_text": text, "full_text": text, "final_links": [], "requests": []}
    if rows:
        out["final_row_texts"] = list(rows)
    if cap is not None:
        out["final_answer_contexts"] = cap
    return out


def _dict_cap(answer, field_contexts):
    return {"answer": dict(answer),
            "fields": [{"field": field, "value": answer[field], "contexts": contexts}
                       for field, contexts in field_contexts.items()]}


def test_exact_dict_table_row_binds_slot_without_trusting_the_echoed_slot_field():
    answer = {"version": "Widget 2.4.0", "release_date": "2024-05-10", "change_count": "42"}
    res = _res(answer, RELEASES, rows=["Widget 2.4.0 2024-05-10 42"])
    hit = _hit({"version": "Widget 2.4.0"}, RELEASES)

    assert sg.shape_target_refusal("find widget version Widget 2.4.0", res, hit, {"version": "Widget 2.4.0"},
                                   start_url=RELEASES) is None
    assert res["identity_evidence"]["path"] == "row"


def test_shape_dict_table_row_binds_the_new_slot_value():
    answer = {"version": "Widget 2.5.0", "release_date": "2024-08-14", "change_count": "57"}
    res = _res(answer, RELEASES, rows=["Widget 2.5.0 2024-08-14 57"])
    hit = _hit({"version": "Widget 2.4.0"}, RELEASES)

    assert sg.shape_target_refusal("find widget version Widget 2.5.0", res, hit, {"version": "Widget 2.5.0"},
                                   start_url=RELEASES) is None


def test_spec_dtdd_dict_row_binds_parameter_in_one_group():
    answer = {"default_setting": "2000", "maximum_compile_time_value": "32767"}
    row = ("SQLITE_MAX_COLUMN The default setting is 2000. You can change it at compile time "
           "to values as large as 32767.")
    res = _res(answer, "https://sqlite.org/limits.html", rows=[row])
    hit = _hit({"parameter": "SQLITE_MAX_COLUMN"}, "https://sqlite.org/limits.html")

    assert sg.shape_target_refusal("find SQLITE_MAX_COLUMN", res, hit, {"parameter": "SQLITE_MAX_COLUMN"},
                                   start_url="https://sqlite.org/limits.html") is None


def test_plain_body_prose_is_not_a_dict_row_even_when_it_is_concise():
    answer = {"default_setting": "2000", "maximum_compile_time_value": "32767"}
    prose = ("The default setting for SQLITE_MAX_COLUMN is 2000. You can change it at compile time "
             "to values as large as 32767.")
    res = _res(answer, "https://sqlite.org/limits.html", text=prose)
    hit = _hit({"parameter": "SQLITE_MAX_COLUMN"}, "https://sqlite.org/limits.html")

    assert sg.shape_target_refusal("find SQLITE_MAX_COLUMN", res, hit, {"parameter": "SQLITE_MAX_COLUMN"},
                                   start_url="https://sqlite.org/limits.html")


def test_status_multifield_dict_binds_purpose_through_the_header_field_context():
    answer = {"reason_phrase": "Rate Limited", "response_header": "Retry-Later"}
    purpose_row = "799 Rate Limited: a Retry-Later header is the retry delay guidance for this response."
    context = {"row": purpose_row, "column": "", "sections": []}
    cap = _dict_cap(answer, {"response_header": [dict(context)], "reason_phrase": [dict(context)]})
    res = _res(answer, STATUS, cap=cap, title="799 Rate Limited", text=purpose_row)
    hit = _hit({"status_code": "799", "header_purpose": "the retry delay guidance"}, STATUS)
    params = {"status_code": "799", "header_purpose": "the retry delay guidance"}

    assert sg.shape_target_refusal("find 799 and the header for the retry delay guidance",
                                   res, hit, params, start_url=STATUS) is None
    paths = {row["slot"]: row["path"] for row in res["identity_evidence"]["bindings"]}
    assert paths["status_code"] == "heading" and paths["header_purpose"] == "row"


def test_dict_answer_context_preserves_joint_row_and_column_binding():
    answer = {"value": "Boolean"}
    row = "dragging Boolean true Allow dragging slides."
    cap = _dict_cap(answer, {"value": [{"row": row, "column": "Value", "sections": ["Options grid"]}]})
    res = _res(answer, "https://widgets.test/carousel", rows=[row], cap=cap)
    hit = _hit({"option": "fade", "field": "VALUE"}, "https://widgets.test/carousel")
    params = {"option": "dragging", "field": "VALUE"}

    assert sg.shape_target_refusal("which VALUE is listed for dragging", res, hit, params,
                                   start_url="https://widgets.test/carousel") is None
    paths = {row["slot"]: row["path"] for row in res["identity_evidence"]["bindings"]}
    assert paths["option"] == "row" and paths["field"] == "column"


def test_dict_answer_context_can_bind_a_section_heading():
    answer = {"default": "10000"}
    cap = _dict_cap(answer, {"default": [{"row": "", "column": "",
                                          "sections": ["handshakeWindow", "Transport options"]}]})
    res = _res(answer, "https://relay.test/options", cap=cap)
    hit = _hit({"option": "heartbeatWindow"}, "https://relay.test/options")

    assert sg.shape_target_refusal("what does handshakeWindow default to", res, hit,
                                   {"option": "handshakeWindow"}, start_url="https://relay.test/options") is None
    assert res["identity_evidence"]["path"] == "section"


def test_wrong_row_dict_is_refused():
    answer = {"version": "Widget 2.4.0", "release_date": "2024-08-14", "change_count": "57"}
    res = _res(answer, RELEASES, rows=["Widget 2.5.0 2024-08-14 57"])
    hit = _hit({"version": "Widget 2.3.0"}, RELEASES)

    why = sg.shape_target_refusal("find widget version Widget 2.4.0", res, hit, {"version": "Widget 2.4.0"}, start_url=RELEASES)
    assert why and "does not reflect current slot 'version'" in why


def test_dict_answer_context_rejects_fields_mixed_across_rows():
    answer = {"release_date": "2024-05-10", "change_count": "42"}
    row_a = "Widget 2.4.0 2024-05-10"
    row_b = "Widget 2.5.0 42"
    cap = _dict_cap(answer, {
        "release_date": [{"row": row_a, "column": "", "sections": []}],
        "change_count": [{"row": row_b, "column": "", "sections": []}],
    })
    res = _res(answer, RELEASES, rows=[row_a, row_b], cap=cap)
    hit = _hit({"version": "Widget 2.3.0"}, RELEASES)

    why = sg.shape_target_refusal("find widget version Widget 2.4.0", res, hit,
                                  {"version": "Widget 2.4.0"}, start_url=RELEASES)

    assert why and "does not reflect current slot 'version'" in why


def test_dict_answer_context_rejects_fields_mixed_across_columns():
    answer = {"lowest": "8", "highest": "42"}
    columns = {"lowest": "Value", "highest": "Other"}
    cap = _dict_cap(answer, {
        field: [{"row": "", "column": column, "sections": ["Options grid"]}]
        for field, column in columns.items()
    })
    res = _res(answer, "https://widgets.test/options", cap=cap)
    hit = _hit({"field": "Value"}, "https://widgets.test/options")

    why = sg.shape_target_refusal("what Value is listed", res, hit, {"field": "Value"},
                                  start_url="https://widgets.test/options")

    assert why and "does not reflect current slot 'field'" in why


def test_dict_answer_context_accepts_fields_sharing_the_bound_column():
    answer = {"lowest": "8", "highest": "42"}
    cap = _dict_cap(answer, {
        field: [{"row": "", "column": "Value", "sections": ["Options grid"]}]
        for field in answer
    })
    res = _res(answer, "https://widgets.test/options", cap=cap)
    hit = _hit({"field": "Value"}, "https://widgets.test/options")

    assert sg.shape_target_refusal("what Value is listed", res, hit, {"field": "Value"},
                                   start_url="https://widgets.test/options") is None
    assert res["identity_evidence"]["path"] == "column"


def test_slot_echo_only_dict_is_never_identity():
    answer = {"version": "Widget 2.4.0"}
    res = _res(answer, RELEASES, rows=["Widget 2.4.0 2024-05-10 42"])
    hit = _hit({"version": "Widget 2.3.0"}, RELEASES)

    assert sg.shape_target_refusal("find widget version Widget 2.4.0", res, hit, {"version": "Widget 2.4.0"}, start_url=RELEASES)


def test_unrelated_body_text_is_not_a_dict_row_identity():
    answer = {"release_date": "2024-05-10", "change_count": "42"}
    body = "Footer navigation mentions Widget 2.4.0 2024-05-10 42 for an unrelated link"
    res = _res(answer, RELEASES, text=body)
    hit = _hit({"version": "Widget 2.4.0"}, RELEASES)

    assert sg.shape_target_refusal("find widget version Widget 2.4.0", res, hit, {"version": "Widget 2.4.0"}, start_url=RELEASES)


def test_stale_dict_answer_contexts_are_not_evidence():
    purpose_row = "Retry-Later indicates the retry delay guidance."
    cap = _dict_cap({"response_header": "Retry-Later"}, {"response_header": [{"row": purpose_row}]})
    res = _res({"response_header": "Retry-Later"}, STATUS, cap=cap)
    hit = _hit({"header_purpose": "the retry delay guidance"}, STATUS)
    params = {"header_purpose": "the retry delay guidance"}
    assert sg.shape_target_refusal("header purpose", res, hit, params, start_url=STATUS) is None

    stale = dict(res, answer={"response_header": "Retry-Later", "reason_phrase": "Rate Limited"})
    assert sg._answer_contexts(stale) == []
    assert sg.shape_target_refusal("header purpose", stale, hit, params, start_url=STATUS)
    case_changed = dict(res, answer={"response_header": "retry-after"})
    assert sg._answer_contexts(case_changed) == []


def test_cleaned_numeric_dict_answer_still_matches_its_capture():
    answer = {"default_setting": 2000, "maximum_compile_time_value": 32767}
    row = "The default setting for SQLITE_MAX_COLUMN is 2000, with compile-time values as large as 32767."
    cap = {"answer": dict(answer), "fields": [
        {"field": "default_setting", "value": "2000", "contexts": [{"row": row}]},
        {"field": "maximum_compile_time_value", "value": "32767", "contexts": [{"row": row}]},
    ]}
    res = _res(sg.clean_answer(answer), "https://sqlite.org/limits.html", cap=cap)

    assert sg._answer_contexts(res)


def test_dict_scalar_values_split_across_rows_do_not_cooccur():
    answer = {"release_date": "2024-05-10", "change_count": "42"}
    res = _res(answer, RELEASES, rows=["Widget 2.4.0 2024-05-10", "Widget 2.4.0 42"])
    hit = _hit({"version": "Widget 2.4.0"}, RELEASES)

    assert sg.shape_target_refusal("find widget version Widget 2.4.0", res, hit, {"version": "Widget 2.4.0"}, start_url=RELEASES)


def test_overlong_container_is_not_a_dict_row_identity():
    answer = {"release_date": "2024-05-10", "change_count": "42"}
    row = ("Widget 2.4.0 2024-05-10 42 " + "padding " * 200)[:1001]
    res = _res(answer, RELEASES, rows=[row])
    hit = _hit({"version": "Widget 2.4.0"}, RELEASES)

    assert sg.shape_target_refusal("find widget version Widget 2.4.0", res, hit, {"version": "Widget 2.4.0"}, start_url=RELEASES)


def test_new_prose_blocks_do_not_widen_scalar_row_identity():
    block = "The default setting for SQLITE_MAX_COLUMN is 2000."
    res = _res("2000", "https://sqlite.org/limits.html", rows=[block])
    res["final_block_texts"] = [block]
    hit = _hit({"parameter": "SQLITE_MAX_COLUMN"}, "https://sqlite.org/limits.html")

    assert sg.shape_target_refusal("find SQLITE_MAX_COLUMN", res, hit, {"parameter": "SQLITE_MAX_COLUMN"},
                                   start_url="https://sqlite.org/limits.html")


def test_compiled_field_contexts_do_not_use_another_fields_current_value_as_proof():
    answer = {"season": "Winter", "note": "Spring"}
    res = {
        "answer": answer,
        "final_answer_field_contexts": {
            "season": {"answer": "Spring",
                       "contexts": [{"row": "Spring catalog", "column": "", "sections": []}]},
        },
    }
    assert sg._answer_contexts(res) == []


def test_compile_worker_connections_remain_bound_to_their_originating_store(monkeypatch, tmp_path):
    isolated = tmp_path / "isolated.db"
    restored = tmp_path / "restored.db"
    monkeypatch.setattr(store, "DB", isolated)
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setattr(store, "SCRIPT_CACHE", tmp_path / "scripts")
    monkeypatch.setattr(store, "EXPORT", tmp_path / "maps")
    monkeypatch.setattr(store, "EXPORT_PRIVATE", tmp_path / "private")
    script = tmp_path / "shape.py"
    script.write_text('def run(page, params):\n    return "x"\n', encoding="utf-8")
    task_text = "color of blue"
    sig = {"kind": "text"}
    key = store.save_shape("s.org", "color of {name}", None, {"name": "blue"}, str(script), sig, task_text,
                           live_verified=True)
    assert key
    assert store.index_task("s.org", task_text, key, {"name": "blue"}, sig) is True
    snapshot = sg._compile_store_snapshot()
    monkeypatch.setattr(store, "DB", restored)
    seen, errors = [], []

    def worker():
        try:
            with sg._compile_store_bound(snapshot):
                conn = store.conn()
                try:
                    seen.extend(row[2] for row in conn.execute("PRAGMA database_list"))
                finally:
                    conn.close()
                if not store.save_compiled("s.org", task_text, {"url": "https://s.org/x"}):
                    errors.append(AssertionError("snapshot-bound save_compiled refused the write"))
        except Exception as e:  # noqa: BLE001 - surfaced as the assertion below, not hidden in the thread
            errors.append(e)

    th = threading.Thread(target=worker)
    th.start()
    th.join(5)

    assert not th.is_alive()
    assert errors == []
    assert seen and Path(seen[0]).resolve() == isolated.resolve()
    conn = store.conn()
    try:
        current = conn.execute("PRAGMA database_list").fetchone()[2]
    finally:
        conn.close()
    assert Path(current).resolve() == restored.resolve()
    counts = {}
    for label, path in (("isolated", isolated), ("restored", restored)):
        check = store.connect(path)
        try:
            counts[label] = check.execute("SELECT count(*) FROM compiled").fetchone()[0]
        finally:
            check.close()
    assert counts == {"isolated": 1, "restored": 0}


def test_drain_compile_threads_reports_timeouts_and_can_wait_until_finished():
    release = threading.Event()

    def work():
        release.wait(2)

    th = threading.Thread(target=work)
    th.start()
    with sg.COMPILE_THREADS_LOCK:
        sg.COMPILE_THREADS.append(th)
    try:
        assert sg.drain_compile_threads(timeout_s=0) is False
        release.set()
        assert sg.drain_compile_threads(timeout_s=None) is True
    finally:
        release.set()
        th.join(2)
        with sg.COMPILE_THREADS_LOCK:
            if th in sg.COMPILE_THREADS:
                sg.COMPILE_THREADS.remove(th)


@pytest.fixture(scope="module")
def browser():
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        try:
            yield b
        finally:
            b.close()


def test_rt_captures_dict_field_contexts_and_structured_rows_but_not_prose(browser, monkeypatch):
    monkeypatch.setenv("ATLAS_EFFECT_CLASS", "read_only")
    monkeypatch.setenv("ATLAS_PARAMS", json.dumps({"__atlas_allowed_host": "example.test",
                                                   "__max_external_operations": 0}))
    long_text = "padding " * 160
    html = f"""<html><body><main><h1>Docs</h1>
    <table><thead><tr><th>Version</th><th>Date</th><th>Fixes</th></tr></thead>
    <tbody><tr><td>Widget 2.4.0</td><td>2024-05-10</td><td>42</td></tr>
    <tr><td>{long_text}</td></tr></tbody></table>
    <p>A Retry-Later header indicates the retry delay guidance.</p>
    <dl><dt>@deferred</dt><dd>Mark a routine as postponed until idle.</dd></dl>
    <footer><ul><li>Widget 2.4.0 2024-05-10 42 footer row</li></ul>Widget 2.4.0 2024-05-10 42 footer navigation prose</footer>
    <p>{long_text}</p>
    </main></body></html>"""
    answer = {"release_date": "2024-05-10", "change_count": "42", "response_header": "Retry-Later"}

    def run(page):
        page.set_content(html)
        return dict(answer)

    res = rt.run_in_browser(browser, run)
    assert res.get("error") is None, res.get("error")
    cap = res.get("final_answer_contexts")
    assert isinstance(cap, dict) and cap.get("answer") == answer
    fields = {row["field"]: row for row in cap.get("fields") or []}
    assert {"release_date", "change_count", "response_header"} <= set(fields)
    assert any("Widget 2.4.0" in ctx.get("row", "") for ctx in fields["release_date"]["contexts"])
    assert fields["response_header"]["contexts"]
    assert not any("retry delay" in ctx.get("row", "") for ctx in fields["response_header"]["contexts"])

    rows = res.get("final_row_texts") or []
    blocks = res.get("final_block_texts") or []
    assert any("Widget 2.4.0 2024-05-10 42" == row for row in rows)
    assert any("@deferred Mark a routine as postponed until idle." == row for row in rows)
    assert not any("the retry delay guidance" in row for row in rows)
    assert not any("the retry delay guidance" in row for row in blocks)
    assert not any("footer navigation prose" in row for row in rows)
    assert not any("footer row" in row for row in rows)
    assert not any(len(row) > 1000 for row in rows)
    assert not any(row.startswith("padding padding") for row in rows)


def test_rt_answer_context_ignores_hidden_headings_and_hidden_dtdd_siblings(browser, monkeypatch):
    monkeypatch.setenv("ATLAS_EFFECT_CLASS", "read_only")
    monkeypatch.setenv("ATLAS_PARAMS", json.dumps({"__atlas_allowed_host": "example.test",
                                                   "__max_external_operations": 0}))
    html = """<html><body><main>
    <h1>Visible overview</h1>
    <h2 style="display:none">Hidden Target Section</h2>
    <dl><dt>Visible term</dt><dd style="display:none">hidden target token</dd><dd>Visible answer</dd></dl>
    </main></body></html>"""

    def run(page):
        page.set_content(html)
        return "Visible answer"

    res = rt.run_in_browser(browser, run)
    assert res.get("error") is None, res.get("error")
    contexts = (res.get("final_answer_contexts") or {}).get("contexts") or []
    assert contexts
    assert all("hidden target token" not in ctx.get("row", "") for ctx in contexts)
    assert all("Hidden Target Section" not in section for ctx in contexts for section in ctx.get("sections", []))
    assert any(ctx.get("row") == "Visible term Visible answer" for ctx in contexts)
    assert not any("hidden target token" in row for row in (res.get("final_row_texts") or []))


def test_rt_numeric_answer_context_never_matches_inside_decimal_or_grouped_numbers(browser, monkeypatch):
    monkeypatch.setenv("ATLAS_EFFECT_CLASS", "read_only")
    monkeypatch.setenv("ATLAS_PARAMS", json.dumps({"__atlas_allowed_host": "example.test",
                                                   "__max_external_operations": 0}))

    def decimal_only(page):
        page.set_content("<html><body><main><div>1.5</div><div>1,500</div></main></body></html>")
        return "1"

    res = rt.run_in_browser(browser, decimal_only)
    assert res.get("error") is None, res.get("error")
    assert not res.get("final_answer_contexts")

    def exact(page):
        page.set_content("<html><body><main><div>1.5</div><span>1</span></main></body></html>")
        return "1"

    res = rt.run_in_browser(browser, exact)
    assert res.get("error") is None, res.get("error")
    assert res.get("final_answer_contexts", {}).get("contexts")
