"""Offline tests for the wave-2 scriptgen fixes (purge-2 / hunt-7):
flat-dict HTTP compilation gating, URL-embedded slot template masking, _start_url in saved shapes,
shape output-contract compatibility, SyntaxWarning guard, VERIFIER_BATCH batch schema."""
import sys
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from atlas import scriptgen  # noqa: E402
from atlas.contract import StepSpec  # noqa: E402


# --- hunt-7 #10: VERIFIER_BATCH must carry the batch schema, not the single-run one ---

def test_verifier_batch_substitution_actually_applied():
    assert scriptgen._VERIFIER_BATCH_REPLACED == 1


def test_verifier_batch_has_runs_schema():
    assert '"runs"' in scriptgen.VERIFIER_BATCH
    assert "SEVERAL finished runs" in scriptgen.VERIFIER_BATCH


def test_verifier_batch_drops_single_run_schema():
    assert 'Return JSON {"verdict"' not in scriptgen.VERIFIER_BATCH


def test_verifier_single_prompt_untouched():
    assert 'Return JSON {"verdict"' in scriptgen.VERIFIER


# --- hunt-7 #9: SyntaxWarning guard ---

def test_guard_rejects_invalid_escape_sequence():
    code = 'def run(page, params):\n    x = "abc\sdef"\n    return x\n'
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # the test file itself must not warn; guard does its own capture
        try:
            scriptgen.guard(code)
        except scriptgen.GuardError as e:
            msg = str(e)
            assert "syntax warning" in msg
            assert 'r"""' in msg  # instructs the writer to use raw strings
            assert "escape backslashes" in msg
            return
    raise AssertionError("guard accepted an invalid escape sequence")


def test_guard_accepts_raw_string_regex():
    code = 'def run(page, params):\n    x = r"abc\sdef"\n    return x\n'
    scriptgen.guard(code)  # no error


def test_guard_accepts_escaped_backslash():
    b = chr(92)
    code = "def run(page, params):" + chr(10) + "    x = " + chr(34) + "abc" + b + b + "sdef" + chr(34) + chr(10) + "    return x" + chr(10)
    scriptgen.guard(code)  # no error


def test_guard_still_rejects_plain_syntax_error():
    try:
        scriptgen.guard("def run(page, params)\n    pass\n")
    except scriptgen.GuardError as e:
        assert "syntax error" in str(e)
        return
    raise AssertionError("guard accepted broken syntax")


# --- purge-2: flat-dict compileable answer gate ---

def test_compileable_answer_value_scalar():
    assert scriptgen._compileable_answer_value("hello")


def test_compileable_answer_value_flat_dict():
    assert scriptgen._compileable_answer_value({"a": "x", "b": 3, "c": 2.5})


def test_compileable_answer_value_rejects_bool_nested_empty():
    assert not scriptgen._compileable_answer_value({"a": True})
    assert not scriptgen._compileable_answer_value({"a": {"nested": 1}})
    assert not scriptgen._compileable_answer_value({"a": [1]})
    assert not scriptgen._compileable_answer_value({"a": ""})
    assert not scriptgen._compileable_answer_value({"a": None})
    assert not scriptgen._compileable_answer_value({})
    assert not scriptgen._compileable_answer_value({"": "x"})
    assert not scriptgen._compileable_answer_value([1, 2])
    assert not scriptgen._compileable_answer_value(None)


def test_answer_contexts_consumes_compiled_field_contexts():
    res = {
        "answer": {"season": "Spring", "year": "2024"},
        "final_answer_field_contexts": {
            "season": {"answer": "Spring",
                       "contexts": [{"row": "Spring 2024 catalog", "column": "", "sections": []}]},
            "year": {"answer": "2024",
                     "contexts": [{"row": "Spring 2024 catalog", "column": "", "sections": []}]},
        },
    }
    ctxs = scriptgen._answer_contexts(res)
    assert ctxs, "compiled final_answer_field_contexts must feed the identity path"
    assert any(c.get("answer_value") == "Spring" and c.get("field") == "season" for c in ctxs)


def test_answer_contexts_rejects_stale_field_contexts():
    res = {
        "answer": {"season": "Winter"},
        "final_answer_field_contexts": {
            "season": {"answer": "Spring",
                       "contexts": [{"row": "Spring catalog", "column": "", "sections": []}]},
        },
    }
    assert scriptgen._answer_contexts(res) == []


def test_answer_contexts_validate_explicit_original_answer_snapshot():
    res = {
        "answer": {"season": "Winter"},
        "final_answer_field_contexts": {
            "__answer__": {"season": "Spring"},
            "season": {"answer": "Winter",
                       "contexts": [{"row": "Winter catalog", "column": "", "sections": []}]},
        },
    }
    assert scriptgen._answer_contexts(res) == []


# --- hunt-7 #4: URL-embedded slot template masking ---

def _fill(example, slots, task):
    shapes = [{"slots": slots, "example_task": example, "key": "k"}]
    hit, params = scriptgen.template_fill(task, shapes)
    return hit, params


def test_template_fill_slot_in_url_and_prose():
    example = "What does HTTP status 429 mean at https://example.com/Status/429 reference page?"
    hit, params = _fill(example, {"code": "429"},
                        "What does HTTP status 503 mean at https://example.com/Status/503 reference page?")
    assert hit and params == {"code": "503"}


def test_template_fill_glued_url_version():
    example = "What is new in Unicode 16.0.0, see https://unicode.org/versions/Unicode16.0.0/ changelog?"
    hit, params = _fill(example, {"version": "16.0.0"},
                        "What is new in Unicode 17.0.0, see https://unicode.org/versions/Unicode17.0.0/ changelog?")
    assert hit and params == {"version": "17.0.0"}


def test_template_fill_inconsistent_url_prose_rejected():
    example = "What does HTTP status 429 mean at https://example.com/Status/429 reference page?"
    hit, _ = _fill(example, {"code": "429"},
                   "What does HTTP status 503 mean at https://example.com/Status/404 reference page?")
    assert not hit


def test_template_fill_plain_shape_still_works():
    hit, params = _fill("How many rows does status 429 have?", {"code": "429"},
                        "How many rows does status 503 have?")
    assert hit and params == {"code": "503"}


def test_template_fill_coincidental_prose_repeat_still_ambiguous():
    # repeated prose value without URL evidence must not become one logical slot
    example = "List 10 cities with more than 10 million people"
    pattern = scriptgen._example_pattern(example, {"count": "10"})
    assert pattern is None


# --- hunt-7 #5/#6: shape contract compatibility ---

def _want(**kw):
    base = {"task_kind": "extract_value", "effect_class": "read_only", "start_url": "https://a.example/",
            "postcondition": "", "answer_format": ""}
    base.update(kw)
    return base


def test_shape_contract_compatible_same():
    donor = {"task_kind": "extract_value", "effect_class": "read_only", "start_url": "https://other.example/"}
    assert scriptgen._shape_contract_compatible(donor, _want())


def test_shape_contract_different_start_url_still_compatible():
    donor = {"task_kind": "extract_value", "effect_class": "read_only", "start_url": "https://different.example/x"}
    assert scriptgen._shape_contract_compatible(donor, _want())


def test_shape_contract_task_kind_mismatch_rejected():
    donor = {"task_kind": "extract_records", "effect_class": "read_only"}
    assert not scriptgen._shape_contract_compatible(donor, _want())


def test_shape_contract_effect_class_mismatch_rejected():
    donor = {"task_kind": "extract_value", "effect_class": "write"}
    assert not scriptgen._shape_contract_compatible(donor, _want())


def test_shape_contract_schema_mismatch_rejected():
    donor = {"task_kind": "extract_value", "effect_class": "read_only",
             "output_schema": {"type": "object", "properties": {"a": {"type": "string"}}}}
    assert not scriptgen._shape_contract_compatible(donor, _want())
    want = _want(output_schema={"type": "object", "properties": {"a": {"type": "string"}}})
    assert scriptgen._shape_contract_compatible(donor, want)


def test_shape_contract_postcondition_mismatch_rejected():
    donor = {"task_kind": "extract_value", "effect_class": "read_only", "postcondition": "url_changed"}
    assert not scriptgen._shape_contract_compatible(donor, _want())



# --- wave-3 regressions: URL ambiguity, legacy contract defaults, scalar schemas, isolated output ---

def test_template_fill_repeated_token_inside_one_url_is_ambiguous():
    example = "What is returned at https://example.com/v429/status/429?"
    hit, _ = _fill(example, {"code": "429"}, "What is returned at https://example.com/v503/status/503?")
    assert not hit


def test_descriptive_purpose_hint_is_not_a_slot_identity():
    assert scriptgen._descriptive_hint_slot_value("how long to wait before making a new request") is True


def test_shape_contract_missing_donor_kind_and_effect_are_legacy_defaults():
    assert scriptgen._shape_contract_compatible({}, _want())


def test_shape_contract_schema_comparison_is_canonical_but_constraint_exact():
    donor_schema = {"type": "object", "properties": {"a": {"type": "string", "minLength": 2}}}
    want_schema = {"properties": {"a": {"minLength": 2, "type": "string"}}, "type": "object"}
    donor = {"task_kind": "extract_value", "effect_class": "read_only", "output_schema": donor_schema}
    assert scriptgen._shape_contract_compatible(donor, _want(output_schema=want_schema))
    constrained = {"type": "object", "properties": {"a": {"type": "string", "minLength": 3}}}
    assert not scriptgen._shape_contract_compatible(donor, _want(output_schema=constrained))


def test_shape_contract_postcondition_comparison_is_canonical():
    donor = {"task_kind": "extract_value", "effect_class": "read_only",
             "postcondition": {"url_changed": True, "text_contains": "done"}}
    want = _want(postcondition={"text_contains": "done", "url_changed": True})
    assert scriptgen._shape_contract_compatible(donor, want)
    changed = _want(postcondition={"text_contains": "done", "url_changed": False})
    assert not scriptgen._shape_contract_compatible(donor, changed)


def _scalar_res(answer):
    return {"answer": answer, "final_url": "https://example.test/", "final_text": str(answer),
            "full_text": str(answer), "final_title": "Example", "final_links": [], "requests": [],
            "evidence": []}


def test_grounding_coerces_clean_scalar_schema_strings():
    spec = StepSpec(task="How many?", site="example.test", output_schema={"type": "integer"})
    res = _scalar_res("42")
    assert scriptgen.grounding(res, "example.test", spec) is None
    assert res["answer"] == 42

    spec = StepSpec(task="What ratio?", site="example.test", output_schema={"type": "number"})
    res = _scalar_res("3.14")
    assert scriptgen.grounding(res, "example.test", spec) is None
    assert res["answer"] == 3.14

    spec = StepSpec(task="Is it enabled?", site="example.test", output_schema={"type": "boolean"})
    res = _scalar_res("true")
    assert scriptgen.grounding(res, "example.test", spec) is None
    assert res["answer"] is True


def test_apply_quote_preserves_equivalent_typed_numeric_scalar():
    res = _scalar_res(42)
    res["final_text"] = res["full_text"] = "42.0"
    assert scriptgen.apply_quote(res, {"answer_span": "42.0"}, {"type": "integer"}) is None
    assert res["answer"] == 42
    res = _scalar_res(42)
    res["final_text"] = res["full_text"] = "not numeric"
    why = scriptgen.apply_quote(res, {"answer_span": "not numeric"}, {"type": "integer"})
    assert why and "scalar replacement" in why


def test_computation_error_accepts_typed_numeric_scalar_rendering():
    res = _scalar_res(1)
    res["evidence"] = [{"label": "row", "quote": "row", "value": {}, "url": "https://example.test/"}]
    res["computation"] = {"op": "count", "evidence_indices": [0], "computed_value": 1,
                          "formatted": "1", "unit": "", "precision": 2}
    assert scriptgen.computation_error(res, "example.test", schema={"type": "integer"}) is None


def test_contract_prompt_tells_writer_to_return_typed_scalar():
    spec = StepSpec(task="How many?", site="example.test", output_schema={"type": "integer"})
    prompt = scriptgen._contract_prompt(spec)
    assert "typed JSON scalar" in prompt and "42" in prompt


def test_generated_output_dir_uses_atlas_generated_env(monkeypatch, tmp_path):
    out = tmp_path / "isolated-generated"
    monkeypatch.setenv("ATLAS_GENERATED", str(out))
    path = scriptgen.write_file("example.test", "what is shown", "def run(page, params):\n    return 'x'", 1)
    assert path.is_file()
    assert out in path.parents
