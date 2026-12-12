"""Leaf output-contract enforcement for object and record answers."""

from atlas import contract
from atlas import scriptgen as sg
from test_step_contract_scriptgen import install_writer_run, run_res


def test_json_schema_required_and_additional_properties_are_enforced():
    schema = {"type": "object", "properties": {"stock": {"type": "boolean"}},
              "required": ["stock"], "additionalProperties": False}
    why = contract.validate_output_keys({"stock_available": True}, schema)
    assert why and "missing required key(s) ['stock']" in why
    assert "unexpected key(s) ['stock_available']" in why
    assert contract.validate_output_keys({"stock": True}, schema) is None


def test_compact_record_schema_required_and_strict_keys_are_enforced():
    schema = {"fields": ["obsoletes"], "field_types": {"obsoletes": "integer"}, "strict_fields": True}
    why = contract.validate_output_keys([{"obsoletes_1": "4"}], schema)
    assert why and "record 0" in why and "missing required key(s) ['obsoletes']" in why
    assert "unexpected key(s) ['obsoletes_1']" in why

    answer = [{"obsoletes": "4"}]
    contract.coerce_records_schema_types(answer, schema)
    assert contract.validate_output_contract(answer, schema) is None
    assert answer == [{"obsoletes": 4}]


def test_declared_types_are_validated_after_coercion():
    schema = {"properties": {"stock": {"type": "boolean"}}, "required": ["stock"]}
    answer = {"stock": "yes"}
    contract.coerce_records_schema_types(answer, schema)
    assert answer == {"stock": True}
    assert contract.validate_output_contract(answer, schema) is None

    bad = {"stock": "perhaps"}
    why = contract.validate_output_contract(bad, schema)
    assert why and "stock" in why and "schema type boolean" in why


def test_wrong_leaf_output_key_is_repaired_with_precise_missing_and_extra_keys(monkeypatch):
    schema = {"type": "object", "properties": {"stock": {"type": "boolean"}},
              "required": ["stock"], "additionalProperties": False}
    wrong = run_res(answer={"stock_available": "yes"}, final_text="Available yes")
    right = run_res(answer={"stock": "yes"}, final_text="Stock yes")
    payloads = [
        {"shape": "stock state", "params": {}, "code": "def run(page, params):\n    return {'stock_available': 'yes'}"},
        {"shape": "stock state", "params": {}, "code": "def run(page, params):\n    return {'stock': 'yes'}"},
    ]
    calls, _runs = install_writer_run(monkeypatch, [wrong, right], writer_payloads=payloads)
    task = {"task": "Is the item in stock?", "site": "example.test", "start_url": "https://example.test/",
            "id": "stock", "output_schema": schema}

    out = sg.solve_script(task, "model", max_writes=2, reuse=False)

    assert out["verified"] is True and out["answer"] == {"stock": True}
    assert len(calls["write"]) == 2 and len(calls["verify"]) == 1
    assert 'Return exactly these keys: ["stock"] in the answer object' in calls["write"][0]
    repair_prompt = calls["write"][1]
    assert "missing required key(s) ['stock']" in repair_prompt
    assert "unexpected key(s) ['stock_available']" in repair_prompt
    assert 'Return exactly these keys: ["stock"] in the answer object' in repair_prompt


def test_wrong_leaf_output_key_is_never_accepted(monkeypatch):
    schema = {"fields": ["obsoletes"], "field_types": {"obsoletes": "integer"}, "strict_fields": True}
    wrong = run_res(answer=[{"obsoletes_1": "4"}], final_text="Obsoletes 4")
    calls, _runs = install_writer_run(monkeypatch, [wrong])
    task = {"task": "How many obsoletes?", "site": "example.test", "start_url": "https://example.test/",
            "id": "obsoletes", "task_kind": "extract_records", "output_schema": schema}

    out = sg.solve_script(task, "model", max_writes=1, reuse=False)

    assert out["verified"] is False and out["answer"] is None
    assert not calls["verify"]  # the deterministic contract failure happens before verification
    assert any("missing required key(s) ['obsoletes']" in e and "unexpected key(s) ['obsoletes_1']" in e
               for e in out["errors"])


def test_patch_repair_output_contract_failure_is_not_verified_or_saved(monkeypatch, tmp_path):
    schema = {"type": "object", "properties": {"stock": {"type": "boolean"}},
              "required": ["stock"], "additionalProperties": False}
    task = {"task": "Is it in stock?", "site": "example.test", "start_url": "https://example.test/",
            "id": "stock-patch", "output_schema": schema}
    spec = contract.StepSpec.from_task(task)
    src = tmp_path / "shape.py"
    src.write_text("def run(page, params):\n    return {}\n", encoding="utf-8")
    entry = {"path": str(src), "key": "k1", "fixed": {}, "slots": {}, "answer_sig": {}}
    monkeypatch.setattr(sg.llm, "call", lambda *a, **k: {
        "json": {"edits": [{"op": "replace", "old": "{}", "new": "{'stock_available': 'yes'}"}]},
        "text": "", "usd": 0.0, "latency_s": 0.0})
    monkeypatch.setattr(sg.drift, "apply_patch", lambda code, edits: "def run(page, params):\n    return {'stock_available': 'yes'}")
    monkeypatch.setattr(sg, "write_file", lambda *a: str(tmp_path / "patched.py"))
    monkeypatch.setattr(sg, "_verify", lambda *a, **k: (_ for _ in ()).throw(AssertionError("verifier ran")))
    monkeypatch.setattr(sg.store, "update_shape_script", lambda *a, **k: (_ for _ in ()).throw(AssertionError("patch saved")))

    def run_fn(path, params):
        return {"answer": {"stock_available": "yes"}, "error": None, "final_url": "https://example.test/item",
                "final_text": "Available yes", "final_links": [], "requests": []}

    errors = []
    got = sg.patch_repair(task, "example.test", None, entry, {}, {}, "drift", "model", None,
                          lambda r, phase: None, run_fn=run_fn, errors=errors, spec=spec)

    assert got is None
    assert any("missing required key(s) ['stock']" in e and "unexpected key(s) ['stock_available']" in e
               for e in errors)


def test_reuse_check_enforces_the_current_output_contract_before_any_form_check():
    schema = {"type": "object", "properties": {"stock": {"type": "boolean"}},
              "required": ["stock"], "additionalProperties": False}
    spec = contract.StepSpec.from_task({"task": "Is it in stock?", "output_schema": schema})
    res = run_res(answer={"stock_available": "yes"}, final_text="Available yes")
    entry = {"answer_sig": {"fields": {"stock_available": {"kind": "text", "len": 3, "words": 1,
                                                         "lead": "", "trail": ""}}}, "template": None}

    why = sg.reuse_check(res, "example.test", None, entry, exact=True, spec=spec)

    assert why and "missing required key(s) ['stock']" in why
    assert "unexpected key(s) ['stock_available']" in why
