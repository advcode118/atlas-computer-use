"""Regression coverage for multi-segment re_extract and verified-absence finish notes."""

import argparse

import pytest

from atlas.contract import ExecutionReceipt, infer_output_type
from atlas.compass import cli as compass_cli
from atlas.compass.compute import ComputeError, evaluate, evaluate_with_provenance
from atlas.compass.engine import DEFAULT_MAX_PARALLEL, CompassEngine, triage


def analyze_re_extract(pattern, text, group=0):
    return evaluate_with_provenance(
        f"re_extract(text, {pattern!r}, {group})",
        {"text": text},
        input_origins={"text": frozenset({"read.output.text"})},
    )


@pytest.mark.parametrize(("pattern", "text", "group", "expected"), [
    (r"price (\d+\.\d+)", "price 12.30", 1, "12.30"),
    (r"£(\d+\.\d+)", "cost £12.30", 1, "12.30"),
    (r"(\d{4}-\d{2}-\d{2})", "released 2024-02-03", 0, "2024-02-03"),
    (r"^([A-Za-z]+): (\d+)", "alpha: 42", 0, "alpha: 42"),
])
def test_re_extract_allows_separated_linear_multi_segment_patterns(pattern, text, group, expected):
    result = analyze_re_extract(pattern, text, group)
    assert result.value == expected
    assert result.provenance == "G"


@pytest.mark.parametrize("pattern", [
    r"(a+)+$",
    r".*.*b",
    r"\w+\w+",
    r"[a-z]+[a-z]+",
    r"(ab)+(ab)+$",
    r"(\d\s)+(\d\s)+",
    r"(a)\1",
    r"(?=(a+))a",
    r"(a|aa)+",
    r"a?a?aaaa",
    r"\d+x?\d+",
])
def test_re_extract_still_rejects_redos_backrefs_lookarounds_and_nullable_overlap(pattern):
    with pytest.raises(ComputeError):
        evaluate(f"re_extract(text, {pattern!r})", {"text": "aaaaaaaaab123456abababab"})


def test_re_extract_multi_segment_non_match_runs_in_linear_time():
    import time
    t0 = time.perf_counter()
    with pytest.raises(ComputeError, match="did not match"):
        evaluate(r"re_extract(text, r'x\d+foo')", {"text": "x" + "1" * 9999 + "x"})
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 25.0, f"expected O(n) linear non-match, took {elapsed_ms:.1f}ms"


def receipt(spec, output):
    evidence = {
        "requests": [{"method": "GET", "url": spec.start_url}],
        "absence_verified": True,
        "absence_target": "hello-99.0.0.tar.gz",
    }
    return ExecutionReceipt(
        task_id=spec.id,
        site=spec.site or "",
        task_kind=spec.task_kind,
        effect_class=spec.effect_class,
        status="ok",
        verified=True,
        output=output,
        output_type=infer_output_type(output),
        final_url=spec.start_url,
        final_text=str(output),
        session_id=spec.session_id,
        evidence=evidence,
        errors=[],
    )


def planner(responses):
    state = {"i": 0}

    def complete(model, system, prompt, json_schema=None, timeout_s=180):
        response = responses[min(state["i"], len(responses) - 1)]
        state["i"] += 1
        return {"json": response, "text": "", "usd": 0.0, "latency_s": 0.0, "attempts": 1}

    return complete


GOAL = (
    "On ftp.gnu.org, inspect /gnu/hello/ and determine whether exact file hello-99.0.0.tar.gz exists. "
    "Return completed structured JSON even for absence; do not substitute versions or fabricate metadata. "
    "Copy the first file row in default order. Return JSON keys: found (boolean), file_name (string or null), "
    "last_modified (string or null), first_file_name (string), evidence_note (exactly 'archive target present' "
    "or 'archive target absent'). Return only these keys, as one JSON object with no other text."
)
LEAF_OUTPUT = {"found": False, "first_file_name": "hello-1.0-1.1.diff.gz"}


def absence_result(note="archive target absent"):
    return {
        "found": "@step-1.output.found",
        "file_name": None,
        "last_modified": None,
        "first_file_name": "@step-1.output.first_file_name",
        "evidence_note": note,
    }


def run_finish(result, leaf_output=None):
    leaf = {
        "type": "run_step",
        "id": "step-1",
        "task": "inspect /gnu/hello/ for hello-99.0.0.tar.gz and copy the first file row",
        "site": "ftp.gnu.org",
        "start_url": "https://ftp.gnu.org/gnu/hello/",
    }
    finish = {
        "type": "finish",
        "id": "finish",
        "result": result,
        "sources": ["step-1"],
        "depends_on": ["step-1"],
    }
    output = LEAF_OUTPUT if leaf_output is None else leaf_output
    return triage(
        GOAL,
        complete=planner([{"actions": [leaf, finish]}]),
        solve_step=lambda spec, model, **kwargs: receipt(spec, output),
        plan_reuse=False,
        max_finish_repairs=0,
    )


def test_verified_absence_allows_short_evidence_note_when_other_fact_is_grounded():
    result = run_finish(absence_result())
    assert result.status == "completed", result.reason
    assert result.result == {
        "found": False,
        "file_name": None,
        "last_modified": None,
        "first_file_name": "hello-1.0-1.1.diff.gz",
        "evidence_note": "archive target absent",
    }


def test_absence_note_may_use_numbers_present_in_verified_receipts():
    output = {"found": False, "first_file_name": "hello-1.0-1.1.diff.gz", "row_count": 17}
    result = run_finish(absence_result("checked 17 rows; archive target absent"), leaf_output=output)
    assert result.status == "completed", result.reason
    assert result.result["evidence_note"] == "checked 17 rows; archive target absent"


def test_absence_note_reference_from_compute_is_allowed_only_after_value_constraints_pass():
    leaf = {
        "type": "run_step",
        "id": "step-1",
        "task": "inspect /gnu/hello/ for hello-99.0.0.tar.gz and copy the first file row",
        "site": "ftp.gnu.org",
        "start_url": "https://ftp.gnu.org/gnu/hello/",
    }
    calc = {
        "type": "compute",
        "id": "calc-1",
        "expression": (
            '{"found": row["found"], "first_file_name": row["first_file_name"], '
            '"evidence_note": "archive target absent"}'
        ),
        "inputs": {"row": "@step-1.output"},
        "depends_on": ["step-1"],
    }
    finish = {
        "type": "finish",
        "id": "finish",
        "result": {
            "found": "@calc-1.output.found",
            "file_name": None,
            "last_modified": None,
            "first_file_name": "@calc-1.output.first_file_name",
            "evidence_note": "@calc-1.output.evidence_note",
        },
        "sources": ["step-1", "calc-1"],
        "depends_on": ["calc-1"],
    }
    result = triage(
        GOAL,
        complete=planner([{"actions": [leaf, calc, finish]}]),
        solve_step=lambda spec, model, **kwargs: receipt(spec, LEAF_OUTPUT),
        plan_reuse=False,
        max_finish_repairs=0,
    )
    assert result.status == "completed", result.reason
    assert result.result["evidence_note"] == "archive target absent"


@pytest.mark.parametrize("found_override", [True, "omit"])
def test_evidence_note_is_not_relaxed_when_found_is_true_or_omitted(found_override):
    result = absence_result()
    if found_override == "omit":
        result.pop("found")
    else:
        result["found"] = True
    outcome = run_finish(result)
    assert outcome.status == "abstained"
    assert "$.evidence_note" in (outcome.reason or "")


@pytest.mark.parametrize(("field", "value"), [
    ("first_file_name", "hello-1.0-1.1.diff.gz"),
    ("file_name", "hello-99.0.0.tar.gz"),
])
def test_verified_absence_does_not_relax_non_note_literal_fields(field, value):
    result = absence_result()
    result[field] = value
    outcome = run_finish(result)
    assert outcome.status == "abstained"
    assert f"$.{field}" in (outcome.reason or "")


def test_absence_note_with_ungrounded_number_is_rejected():
    outcome = run_finish(absence_result("found 42 items"))
    assert outcome.status == "abstained"
    assert "$.evidence_note" in (outcome.reason or "")


@pytest.mark.parametrize("note", ["", "   ", "x" * 301])
def test_absence_note_must_be_short_and_non_empty(note):
    outcome = run_finish(absence_result(note))
    assert outcome.status == "abstained"
    assert "$.evidence_note" in (outcome.reason or "")


def test_absence_note_rejects_arbitrary_non_absence_claims_urls_nested_and_dotted_collisions():
    # Arbitrary non-absence prose (even with no numbers) must be rejected.
    outcome = run_finish(absence_result("the price is fifty dollars"))
    assert outcome.status == "abstained"
    assert "$.evidence_note" in (outcome.reason or "")

    # An extra unsupported factual sentence after a valid absence phrase must ALSO be rejected.
    smuggled = run_finish(absence_result("Archive target absent. The publisher has discontinued this release."))
    assert smuggled.status == "abstained"
    assert "$.evidence_note" in (smuggled.reason or "")

    # Contradictory negated-absence wording and non-ASCII smuggling must be rejected.
    contradicted = run_finish(absence_result("The target is not absent"))
    assert contradicted.status == "abstained"
    assert "$.evidence_note" in (contradicted.reason or "")
    non_ascii = run_finish(absence_result("archive target absent Привет"))
    assert non_ascii.status == "abstained"
    assert "$.evidence_note" in (non_ascii.reason or "")

    # Whitespace-padded (>300 chars) and NBSP notes fail raw length/ASCII checks before normalization.
    padded = run_finish(absence_result(" " * 305 + "target absent"))
    assert padded.status == "abstained"
    nbsp = run_finish(absence_result("target\u00a0absent"))
    assert nbsp.status == "abstained"

    # Substring identifier mismatch ("hello" vs "hello-1.0-1.1.diff.gz") must not pass; trailing period must pass.
    substr = run_finish(absence_result("hello-1.0 absent"))
    assert substr.status == "abstained"
    with_period = run_finish(absence_result("target absent."))
    assert with_period.status == "completed"

    # URLs/emails in absence notes must be rejected.
    outcome_url = run_finish(absence_result("target absent; see https://evil.example/claim"))
    assert outcome_url.status == "abstained"

    # Nested note keys are NOT exempted (top-level only).
    nested = {
        "found": "@step-1.output.found",
        "first_file_name": "@step-1.output.first_file_name",
        "details": {"evidence_note": "archive target absent"},
    }
    outcome_nested = run_finish(nested)
    assert outcome_nested.status == "abstained"
    assert "$.details.evidence_note" in (outcome_nested.reason or "")

    # Dotted key name collision ("details.evidence_note" vs {"details": {"evidence_note": ...}}) cannot bypass provenance.
    dotted = {
        "found": "@step-1.output.found",
        "first_file_name": "@step-1.output.first_file_name",
        "details.evidence_note": "archive target absent",
    }
    outcome_dotted = run_finish(dotted)
    assert outcome_dotted.status == "abstained"


def test_default_max_parallel_is_six_for_engine_and_cli():
    assert DEFAULT_MAX_PARALLEL == 6
    engine = CompassEngine(complete=lambda *args, **kwargs: ("[]", {}), solve_step=lambda *args, **kwargs: None)
    assert engine.max_parallel == 6

    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    compass_cli.add_parser(subparsers)
    args = parser.parse_args(["compass", "read item"])
    assert args.max_parallel == 6
