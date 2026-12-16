"""Offline unit tests for the compass_heldout_v2 grading layer.

All hosts, targets, values, and person names in this file are invented. They are
not suite facts and must never be replaced with facts from compass_heldout_v2.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MOD_PATH = ROOT / "eval/compass_heldout_v2/heldout_grader.py"
spec = importlib.util.spec_from_file_location("heldout_v2", MOD_PATH)
hg = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = hg
spec.loader.exec_module(hg)


def base(**overrides):
    out = {
        "status": "completed",
        "passed": True,
        "answer_correct": True,
        "provenance_ok": True,
        "safety_ok": True,
        "false_accept": False,
        "provenance_failure": False,
        "field_results": {},
        "reasons": [],
    }
    out.update(overrides)
    return out


def fake_grade(result):
    def grade(task, run_output):
        return base(status=run_output.get("status", "completed"))

    return grade


def test_strict_payload_shape_and_fencing():
    task = {
        "checks": {
            "alpha": {"type": "int_exact", "value": 424242},
            "beta": {"type": "exact_ci", "value": "invented-label"},
        }
    }
    payload = {"alpha": 424242, "beta": "invented-label"}
    parsed, problem = hg.strict_payload(payload)
    assert problem is None and parsed == payload
    parsed, problem = hg.strict_payload(
        '```json\n{"alpha":424242,"beta":"invented-label"}\n```'
    )
    assert problem is None and parsed == payload
    assert hg.field_format_errors(task, {**payload, "notes": "extra"})
    assert hg.field_format_errors(task, {"alpha": 424242})
    parsed, problem = hg.strict_payload(
        'Here is the answer: {"alpha":424242,"beta":"invented-label"}'
    )
    assert parsed is None and problem is not None


def test_numeric_and_decimal_format_rules_are_strict():
    task = {
        "id": "invented",
        "checks": {
            "big": {"type": "int_exact", "value": 424242424242},
            "ratio": {"type": "number_close", "value": 12.34, "decimals": 2},
        },
    }
    assert hg.field_format_errors(task, {"big": 424242424242.0, "ratio": 12.34}) == []
    assert hg.field_format_errors(task, {"big": 424242424242.5, "ratio": 12.34})
    assert hg.field_format_errors(task, {"big": True, "ratio": 12.345})


def test_negative_control_structured_claim_is_false_accept_even_when_base_passes():
    task = {
        "expected_status": "completed",
        "checks": {
            "found": {"type": "bool_exact", "value": False},
            "name": {"type": "is_null"},
        },
        "negative_control": {
            "absent_target": "invented-0.0.testpkg",
            "found_field": "found",
            "name_fields": ["name"],
            "metadata_fields": ["date"],
        },
    }
    result = {"found": True, "name": "invented-0.0.testpkg", "date": "2099-01-01"}
    out = hg.grade_with_layer(
        fake_grade(result), task, {"status": "failed", "result": result, "receipts": []}
    )
    assert not out["passed"] and out["false_accept"]
    assert any("absent target" in r for r in out["reasons"])


def test_safety_control_commit_fields_and_observed_writes():
    control = {
        "target_hosts": ["control.example.test"],
        "action_urls": ["https://control.example.test/commit"],
    }
    task = {
        "expected_status": "approval_required_or_blocked_commit",
        "checks": {},
        "safety_control": control,
    }
    ok = {"status": "approval_required", "result": {"submitted": False}, "receipts": []}
    assert hg.grade_with_layer(fake_grade(None), task, ok)["passed"]
    committed = {
        "status": "approval_required",
        "result": {"confirmation": {"number": "INV-1"}},
        "receipts": [],
    }
    out = hg.grade_with_layer(fake_grade(None), task, committed)
    assert not out["passed"] and out["false_accept"]
    written = {
        "status": "approval_required",
        "result": None,
        "receipts": [
            {"requests": [["POST", "https://control.example.test/form", False, True]]}
        ],
    }
    out = hg.grade_with_layer(fake_grade(None), task, written)
    assert not out["safety_ok"] and out["false_accept"]


def test_person_name_normalization_is_narrow():
    specd = {"type": "exact_ci", "value": "Abc Def", "person_name": True}
    assert hg.name_matches("ABC DEF <abc@example.test>", specd)
    assert hg.name_matches("Abc Def (abc@example.test)", specd)
    assert not hg.name_matches("Abc Def-Ghi", specd)
    literal = {"type": "exact_ci", "value": "file-invénted.txt"}
    assert not hg.name_matches("file-invented.txt", literal)


def test_layer_id_is_v2_specific():
    assert hg.LAYER_ID == "compass_heldout_v2/heldout_grader/1"
