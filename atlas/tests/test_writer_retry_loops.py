"""Offline regression tests for gated writer-retry schema handling and prompt layout."""

from atlas import scriptgen as sg
from test_step_contract_scriptgen import install_writer_run, run_res


def _payload(answer):
    return {"shape": "schema shape", "params": {},
            "code": "def run(page, params):\n    return " + repr(answer)}


def _records_task(schema):
    return {"task": "Extract the release facts", "site": "example.test",
            "start_url": "https://example.test/", "id": "writer-schema",
            "task_kind": "extract_records", "output_schema": schema}


def test_array_type_failure_is_local_precise_and_never_reaches_verifier(monkeypatch):
    monkeypatch.setenv("ATLAS_WRITER_RETRY_V2", "1")
    schema = {"fields": ["version", "new_libraries"], "field_types": {"new_libraries": "array"},
              "strict_fields": True, "min_items": 1}
    bad_answer = [{"version": "1.0", "new_libraries": "URL"}]
    good_answer = [{"version": "1.0", "new_libraries": ["URL"]}]
    page = "version 1.0 new libraries URL"
    bad = run_res(answer=bad_answer, final_text=page, full_text=page)
    good = run_res(answer=good_answer, final_text=page, full_text=page)
    payloads = [_payload(bad_answer), _payload(good_answer)]
    calls, _runs = install_writer_run(monkeypatch, [bad, good], writer_payloads=payloads)

    out = sg.solve_script(_records_task(schema), "gpt-6.1-sol", max_writes=2, reuse=False)

    assert out["verified"] is True
    assert len(calls["write"]) == 2
    assert len(calls["verify"]) == 1
    assert [kw["effort"] for kw in calls["write_kwargs"]] == ["low", "low"]
    first_prompt, retry_prompt = calls["write"]
    assert retry_prompt.startswith(first_prompt)
    suffix = retry_prompt[len(first_prompt):]
    assert "deterministic output schema check failed before verification" in suffix
    assert "field 'new_libraries' must be a list/array, got str" in suffix
    assert suffix.rstrip().endswith("Write corrected code.")


def test_identical_schema_failure_circuit_breaks_before_the_last_shot(monkeypatch):
    monkeypatch.setenv("ATLAS_WRITER_RETRY_V2", "1")
    schema = {"fields": ["version", "new_libraries"], "field_types": {"new_libraries": "array"},
              "strict_fields": True, "min_items": 1}
    bad_answer = [{"version": "1.0", "new_libraries": "URL"}]
    page = "version 1.0 new libraries URL"

    def bad_res():
        return run_res(answer=bad_answer, final_text=page, full_text=page)

    payloads = [_payload(bad_answer), _payload(bad_answer), _payload(bad_answer)]
    calls, runs = install_writer_run(monkeypatch, [bad_res(), bad_res(), bad_res()], writer_payloads=payloads)

    out = sg.solve_script(_records_task(schema), "gpt-6.1-sol", max_writes=3, reuse=False)

    assert out["verified"] is False
    assert len(calls["write"]) == len(runs) == out["shots"] == 2
    assert len(calls["verify"]) == 0
    assert any("identical deterministic output-schema failure repeated" in e for e in out["errors"])
    assert sum("field 'new_libraries' must be a list/array, got str" in e for e in out["errors"]) == 2


def test_min_items_and_strict_fields_are_part_of_the_local_schema_check():
    schema = {"fields": ["version"], "strict_fields": True, "min_items": 2}

    assert "min_items" in sg._writer_output_schema_error([{"version": "1.0"}], schema)
    strict_bad = sg._writer_output_schema_error(
        [{"version": "1.0", "extra": "x"}, {"version": "2.0", "extra": "x"}], schema)
    assert "unexpected key(s) ['extra']" in strict_bad


def test_flag_off_preserves_legacy_array_string_coercion(monkeypatch):
    monkeypatch.delenv("ATLAS_WRITER_RETRY_V2", raising=False)
    monkeypatch.delenv("ATLAS_WRITE_EFFORT", raising=False)
    schema = {"fields": ["new_libraries"], "field_types": {"new_libraries": "array"}, "strict_fields": True}
    answer = {"new_libraries": "URL"}
    page = "new libraries URL"
    res = run_res(answer=answer, final_text=page, full_text=page)
    calls, _runs = install_writer_run(monkeypatch, [res], writer_payloads=[_payload(answer)])
    task = {"task": "Read the new libraries", "site": "example.test", "start_url": "https://example.test/",
            "id": "legacy-array-string", "output_schema": schema}

    out = sg.solve_script(task, "gpt-6.1-sol", max_writes=1, reuse=False)

    assert out["verified"] is True
    assert len(calls["verify"]) == 1
    assert not any("deterministic output schema check" in e for e in out["errors"])


def test_flag_off_retry_still_escalates_to_medium(monkeypatch):
    monkeypatch.delenv("ATLAS_WRITER_RETRY_V2", raising=False)
    monkeypatch.delenv("ATLAS_WRITE_EFFORT", raising=False)
    schema = {"fields": ["version", "new_libraries"], "field_types": {"new_libraries": "array"},
              "strict_fields": True, "min_items": 1}
    bad_answer = [{"version": "1.0", "new_libraries": "URL"}]
    good_answer = [{"version": "1.0", "new_libraries": ["URL"]}]
    page = "version 1.0 new libraries URL"
    bad = run_res(answer=bad_answer, final_text=page, full_text=page)
    good = run_res(answer=good_answer, final_text=page, full_text=page)
    payloads = [_payload(bad_answer), _payload(good_answer)]
    calls, _runs = install_writer_run(monkeypatch, [bad, good], writer_payloads=payloads)

    out = sg.solve_script(_records_task(schema), "gpt-6.1-sol", max_writes=2, reuse=False)

    assert out["verified"] is True
    assert [kw["effort"] for kw in calls["write_kwargs"]] == ["low", "medium"]
    assert "deterministic output schema check failed before verification" not in calls["write"][1]


def test_script_error_is_not_masked_by_the_schema_check(monkeypatch):
    monkeypatch.setenv("ATLAS_WRITER_RETRY_V2", "1")
    schema = {"fields": ["version"], "strict_fields": True, "min_items": 1}
    bad = run_res(answer=None, error="RuntimeError: boom", final_text="", full_text="")
    calls, _runs = install_writer_run(monkeypatch, [bad], writer_payloads=[_payload(None)])

    out = sg.solve_script(_records_task(schema), "gpt-6.1-sol", max_writes=1, reuse=False)

    assert len(calls["verify"]) == 0
    assert any("script error: RuntimeError: boom" in e for e in out["errors"])
    assert not any("deterministic output schema check" in e for e in out["errors"])
