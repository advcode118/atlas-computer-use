import json

import pytest

from atlas.compass.diagnostics import (
    DIAGNOSIS_CLASSES,
    Diagnostic,
    diagnose_action_failure,
    diagnose_finish_refusal,
    diagnose_planner_error,
    format_diagnostic_for_planner,
)


class BudgetExceeded(Exception):
    pass


class ToolUseDetected(Exception):
    pass


class PlannerError(Exception):
    pass


class _CliTimedOut(Exception):
    pass


class CallTimedOut(Exception):
    pass


def serialized_size(payload):
    return len(json.dumps(payload, ensure_ascii=True))


def clean_receipt():
    return {
        "status": "failed",
        "script_actions": [],
        "evidence": {
            "requests": [
                {"method": "GET", "url": "request-url"},
                ("HEAD", "request-head-url"),
                {"method": "OPTIONS", "url": "request-options-url"},
            ],
            "requests_lost": False,
            "requests_truncated": False,
        },
    }


def timeout_diagnostic(**kwargs):
    return diagnose_action_failure("run_step", "read operation timed out", **kwargs)


def test_diagnosis_classes_exact_order():
    assert DIAGNOSIS_CLASSES == (
        "finish_wiring",
        "unparameterisable_action",
        "output_contract_mismatch",
        "transient_timeout",
        "external_block",
        "auth_required",
        "not_found",
        "no_leaf_evidence",
        "unknown",
    )


def test_diagnostic_validates_failure_class():
    with pytest.raises(ValueError, match="unknown failure_class"):
        Diagnostic("not-a-class", True, False, False, "summary", "hint")


def test_diagnostic_requires_dict_details():
    with pytest.raises(TypeError, match="details must be a dict"):
        Diagnostic("unknown", True, False, False, "summary", "hint", details=[])


def test_diagnostic_clips_summary_and_repair_hint():
    diag = Diagnostic("unknown", True, False, False, "s" * 400, "h" * 600)
    assert len(diag.summary) == 300
    assert len(diag.repair_hint) == 500
    assert diag.summary.endswith("...")
    assert diag.repair_hint.endswith("...")


def test_diagnostic_to_dict_is_json_serializable_and_normalizes_details():
    diag = Diagnostic(
        "unknown",
        True,
        False,
        False,
        "summary",
        "hint",
        details={"tuple": (1, 2), "set": {"b", "a"}, "infinity": float("inf")},
    )
    data = diag.to_dict()
    encoded = json.dumps(data, sort_keys=True)
    assert encoded
    assert data["details"]["tuple"] == [1, 2]
    assert sorted(data["details"]["set"]) == ["a", "b"]
    assert data["details"]["infinity"] == "inf"


def test_finish_no_ok_leaf_is_recoverable_but_not_auto_retryable():
    diag = diagnose_finish_refusal("no_ok_leaf", "finish refused: no leaf")
    assert diag.failure_class == "no_leaf_evidence"
    assert diag.recoverable is True
    assert diag.auto_retry_readonly is False
    assert diag.fast_fail_external is False
    assert "verified leaf step" in diag.repair_hint
    assert "before calling finish" in diag.repair_hint


def test_finish_missing_leaf_overrides_other_finish_kind():
    diag = diagnose_finish_refusal(
        "ungrounded_literal",
        "finish refused",
        bad_paths=["$.answer"],
        has_ok_leaf=False,
    )
    assert diag.failure_class == "no_leaf_evidence"


def test_finish_ungrounded_literal_names_bounded_paths_and_refs():
    bad_paths = [f"$.p{i}" for i in range(8)]
    refs = [f"@step{i}.output" for i in range(10)]
    diag = diagnose_finish_refusal(
        "ungrounded_literal",
        "finish refused: ungrounded",
        bad_paths=bad_paths,
        available_refs=refs,
    )
    assert diag.failure_class == "finish_wiring"
    assert diag.recoverable is True
    assert "@<step>.output..." in diag.repair_hint
    assert "compute" in diag.repair_hint
    for path in bad_paths[:6]:
        assert path in diag.repair_hint
    assert "$.p6" not in diag.repair_hint
    assert "$.p7" not in diag.repair_hint
    for ref in refs[:8]:
        assert ref in diag.repair_hint
    assert "@step8.output" not in diag.repair_hint
    assert "@step9.output" not in diag.repair_hint
    assert diag.details["available_refs"] == refs[:8]


def test_finish_resolution_error_includes_refs_and_ref_path_directive():
    diag = diagnose_finish_refusal(
        "resolution_error",
        "finish result reference could not be resolved",
        available_refs=["@read.output.name", "@calc.output"],
    )
    assert diag.failure_class == "finish_wiring"
    assert "Fix the @ref path" in diag.repair_hint
    assert "@read.output.name" in diag.repair_hint
    assert "@calc.output" in diag.repair_hint


def test_finish_subject_mismatch_includes_paths_and_subject():
    mismatch = ("$.winner", "@read.output.rows.alpha", "alpha")
    diag = diagnose_finish_refusal("subject_mismatch", "finish refused: wrong subject", subject_mismatch=mismatch)
    assert diag.failure_class == "finish_wiring"
    assert diag.details["result_path"] == "$.winner"
    assert diag.details["reference_path"] == "@read.output.rows.alpha"
    assert diag.details["subject"] == "alpha"
    assert "verified receipt for the requested subject" in diag.repair_hint
    assert "$.winner" in diag.repair_hint
    assert "alpha" in diag.repair_hint


def test_finish_bad_sources_lists_sources_and_ok_only_rule():
    diag = diagnose_finish_refusal("bad_sources", "finish sources bad", bad_sources=["a", "b"])
    assert diag.failure_class == "finish_wiring"
    assert diag.details["bad_sources"] == ["a", "b"]
    assert "a, b" in diag.repair_hint
    assert 'status == "ok"' in diag.repair_hint
    assert "`sources`" in diag.repair_hint


def test_finish_refusal_rejects_unknown_kind():
    with pytest.raises(ValueError, match="unsupported finish refusal kind"):
        diagnose_finish_refusal("something_else", "reason")


@pytest.mark.parametrize(
    "receipt",
    [
        {"status": "external"},
        {"status": "failed", "external": True},
        {"status": "failed", "error": "Just a moment while the challenge runs"},
        {"status": "failed", "error": "blocked by robots.txt disallow rule"},
        {"status": "failed", "error": "HTTP 403 access denied"},
        {"status": "failed", "error": "HTTP 429 too many requests"},
        {"status": "failed", "evidence": {"message": "cloudflare captcha bot challenge"}},
    ],
)
def test_action_external_block_markers_fast_fail(receipt):
    diag = diagnose_action_failure("run_step", None, receipt=receipt)
    assert diag.failure_class == "external_block"
    assert diag.recoverable is False
    assert diag.fast_fail_external is True
    assert diag.auto_retry_readonly is False
    assert "do not retry, bypass, or solve" in diag.repair_hint


def test_action_external_block_has_priority_over_auth_text():
    diag = diagnose_action_failure("run_step", "SIGN_IN_REQUIRED with HTTP 403", receipt=clean_receipt())
    assert diag.failure_class == "external_block"
    assert diag.fast_fail_external is True


@pytest.mark.parametrize(
    "receipt,error",
    [
        ({"status": "auth_expired"}, None),
        ({"status": "auth_required"}, None),
        ({"status": "needs_sign_in"}, None),
        ({"status": "failed"}, "SIGN_IN_REQUIRED"),
        ({"status": "failed"}, "login required"),
        ({"status": "failed"}, "sign in required"),
    ],
)
def test_action_auth_required_is_not_recoverable(receipt, error):
    diag = diagnose_action_failure("run_step", error, receipt=receipt)
    assert diag.failure_class == "auth_required"
    assert diag.recoverable is False
    assert diag.auto_retry_readonly is False
    assert diag.fast_fail_external is False


def test_action_unparameterisable_call_action_tells_planner_not_to_repeat():
    diag = diagnose_action_failure(
        "call_action",
        "missing required param query; no unambiguous substitution",
        action_id="stored-search",
    )
    assert diag.failure_class == "unparameterisable_action"
    assert diag.recoverable is True
    assert diag.auto_retry_readonly is False
    assert "Do NOT repeat call_action" in diag.repair_hint
    assert "stored-search" in diag.repair_hint
    assert "fall back to run_step" in diag.repair_hint


def test_action_unparameterisable_requires_call_action_type():
    diag = diagnose_action_failure("run_step", "missing required param query")
    assert diag.failure_class == "unknown"
    assert diag.failure_class != "unparameterisable_action"


def test_action_output_contract_mismatch_includes_observed_output_keys():
    receipt = clean_receipt()
    receipt["output"] = {"name": "value", "extra": 2}
    diag = diagnose_action_failure("run_step", "output contract missing required key", receipt=receipt)
    assert diag.failure_class == "output_contract_mismatch"
    assert diag.recoverable is True
    assert diag.auto_retry_readonly is False
    assert diag.details["observed_output_keys"] == ["name", "extra"]


def test_action_output_contract_mismatch_omits_keys_for_non_dict_output():
    receipt = clean_receipt()
    receipt["output"] = "plain text"
    diag = diagnose_action_failure("run_step", "output contract schema type mismatch", receipt=receipt)
    assert diag.failure_class == "output_contract_mismatch"
    assert "observed_output_keys" not in diag.details


def test_action_transient_timeout_allows_retry_for_clean_read_only_get_audit():
    diag = timeout_diagnostic(receipt=clean_receipt())
    assert diag.failure_class == "transient_timeout"
    assert diag.recoverable is True
    assert diag.auto_retry_readonly is True


@pytest.mark.parametrize(
    "effect_class,task_kind",
    [
        ("session_write", "extract_value"),
        ("external_commit", "extract_value"),
        ("read_only", "mutate"),
    ],
)
def test_action_timeout_never_auto_retries_mutating_scope(effect_class, task_kind):
    diag = timeout_diagnostic(receipt=clean_receipt(), effect_class=effect_class, task_kind=task_kind)
    assert diag.failure_class == "transient_timeout"
    assert diag.auto_retry_readonly is False


@pytest.mark.parametrize(
    "receipt",
    [
        {"script_actions": ["click"]},
        {"evidence": {"script_actions": ["fill"]}},
        {"evidence": {"requests_lost": True}},
        {"requests_lost": True},
        {"evidence": {"requests_truncated": True}},
        {"requests_truncated": True},
        {"evidence": {"audit_incomplete": True}},
        {"audit_incomplete": True},
        {"request_audit_incomplete": True},
        {"evidence": {"request_audit_error": "lost audit"}},
        {"evidence": {"requests_error": "lost audit"}},
    ],
)
def test_action_timeout_never_auto_retries_incomplete_or_scripted_audit(receipt):
    diag = timeout_diagnostic(receipt=receipt)
    assert diag.failure_class == "transient_timeout"
    assert diag.auto_retry_readonly is False


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_action_timeout_never_auto_retries_write_methods_in_evidence_requests(method):
    receipt = {"evidence": {"requests": [{"method": method, "url": "request-url"}]}}
    diag = timeout_diagnostic(receipt=receipt)
    assert diag.failure_class == "transient_timeout"
    assert diag.auto_retry_readonly is False


def test_action_timeout_never_auto_retries_write_methods_in_top_level_requests():
    receipt = {"requests": [("POST", "request-submit-url")]}
    diag = timeout_diagnostic(receipt=receipt)
    assert diag.failure_class == "transient_timeout"
    assert diag.auto_retry_readonly is False


def test_action_timeout_never_auto_retries_malformed_request_audit():
    diag = timeout_diagnostic(receipt={"evidence": {"requests": {"method": "GET"}}})
    assert diag.failure_class == "transient_timeout"
    assert diag.auto_retry_readonly is False


@pytest.mark.parametrize("action_type", ["inspect_site", "ensure_map", "create_action", "compute", "finish"])
def test_action_timeout_never_auto_retries_non_leaf_action_types(action_type):
    diag = diagnose_action_failure(action_type, "timed out", receipt=clean_receipt())
    assert diag.failure_class == "transient_timeout"
    assert diag.auto_retry_readonly is False


def test_action_call_action_timeout_can_auto_retry_when_clean_and_read_only():
    diag = diagnose_action_failure("call_action", "timed out", receipt=clean_receipt(), action_id="stored")
    assert diag.failure_class == "transient_timeout"
    assert diag.auto_retry_readonly is True


def test_action_whole_run_time_budget_exhaustion_is_not_retryable_timeout():
    diag = diagnose_action_failure(
        "run_step",
        "timeout: time budget exhausted for the whole run",
        receipt=clean_receipt(),
    )
    assert diag.failure_class != "transient_timeout"
    assert diag.auto_retry_readonly is False


def test_action_budget_exhaustion_wins_even_when_timeout_type_is_named():
    diag = diagnose_action_failure(
        "run_step",
        "CallTimedOut: time budget exhausted for the whole run",
        receipt=clean_receipt(),
    )
    assert diag.failure_class != "transient_timeout"
    assert diag.auto_retry_readonly is False


@pytest.mark.parametrize(
    "error",
    [
        "item not found on the verified page",
        "no such entity exists",
        "entity absent from the page",
        "no results for the requested item",
    ],
)
def test_action_not_found_from_error_is_terminal(error):
    diag = diagnose_action_failure("run_step", error, receipt=clean_receipt())
    assert diag.failure_class == "not_found"
    assert diag.recoverable is False
    assert diag.auto_retry_readonly is False
    assert "report not_found cleanly" in diag.repair_hint
    assert "rather than guessing" in diag.repair_hint


def test_action_not_found_from_receipt_status():
    diag = diagnose_action_failure("run_step", None, receipt={"status": "not_found"})
    assert diag.failure_class == "not_found"
    assert diag.recoverable is False


def test_action_unknown_failure_is_recoverable_but_never_auto_retryable():
    diag = diagnose_action_failure("run_step", "unexpected browser state", receipt=clean_receipt())
    assert diag.failure_class == "unknown"
    assert diag.recoverable is True
    assert diag.auto_retry_readonly is False
    assert diag.fast_fail_external is False
    assert "Change approach" in diag.repair_hint


def test_action_details_include_action_context_when_supplied():
    diag = diagnose_action_failure(
        "call_action",
        "unexpected failure",
        action_id="action-1",
        host="host-placeholder",
    )
    assert diag.details["action_type"] == "call_action"
    assert diag.details["action_id"] == "action-1"
    assert diag.details["host"] == "host-placeholder"


def test_planner_budget_exceeded_class_is_not_recoverable():
    diag = diagnose_planner_error(BudgetExceeded("spend cap reached"))
    assert diag.failure_class == "unknown"
    assert diag.recoverable is False
    assert diag.auto_retry_readonly is False


@pytest.mark.parametrize("message", ["budget exhausted", "utilization cap reached", "hard cap hit"])
def test_planner_budget_words_are_not_recoverable(message):
    diag = diagnose_planner_error(RuntimeError(message))
    assert diag.failure_class == "unknown"
    assert diag.recoverable is False
    assert diag.auto_retry_readonly is False


def test_planner_tool_use_detected_is_not_recoverable():
    diag = diagnose_planner_error(ToolUseDetected("planner requested a tool"))
    assert diag.failure_class == "unknown"
    assert diag.recoverable is False
    assert diag.auto_retry_readonly is False


def test_planner_error_class_is_finish_wiring_and_recoverable():
    diag = diagnose_planner_error(PlannerError("malformed planner response"))
    assert diag.failure_class == "finish_wiring"
    assert diag.recoverable is True
    assert diag.auto_retry_readonly is False


@pytest.mark.parametrize("message", ["malformed JSON in planner response", "invalid action schema"])
def test_planner_malformed_json_or_schema_is_finish_wiring(message):
    diag = diagnose_planner_error(ValueError(message))
    assert diag.failure_class == "finish_wiring"
    assert diag.recoverable is True


@pytest.mark.parametrize(
    "message",
    ["not logged in", "subscription required", "quota exhausted", "HTTP 401 unauthorized", "HTTP 403 forbidden"],
)
def test_planner_auth_and_quota_errors_are_not_recoverable(message):
    diag = diagnose_planner_error(RuntimeError(message))
    assert diag.failure_class == "auth_required"
    assert diag.recoverable is False
    assert diag.auto_retry_readonly is False


@pytest.mark.parametrize("message", ["rate limit exceeded", "HTTP 429 too many requests"])
def test_planner_rate_limit_is_external_block(message):
    diag = diagnose_planner_error(RuntimeError(message))
    assert diag.failure_class == "external_block"
    assert diag.recoverable is False
    assert diag.fast_fail_external is True
    assert diag.auto_retry_readonly is False


def test_planner_cli_timeout_class_is_transient_and_auto_retryable():
    diag = diagnose_planner_error(_CliTimedOut("read operation timed out"))
    assert diag.failure_class == "transient_timeout"
    assert diag.recoverable is True
    assert diag.auto_retry_readonly is True


def test_planner_call_timeout_class_is_transient_and_auto_retryable():
    diag = diagnose_planner_error(CallTimedOut("provider call timed out"))
    assert diag.failure_class == "transient_timeout"
    assert diag.recoverable is True
    assert diag.auto_retry_readonly is True


@pytest.mark.parametrize(
    "message",
    ["timed out", "read operation timed out", "connection reset", "HTTP 502", "HTTP 503", "HTTP 504"],
)
def test_planner_transient_timeout_messages_are_auto_retryable(message):
    diag = diagnose_planner_error(RuntimeError(message))
    assert diag.failure_class == "transient_timeout"
    assert diag.recoverable is True
    assert diag.auto_retry_readonly is True


def test_planner_unknown_error_is_not_recoverable():
    diag = diagnose_planner_error(RuntimeError("unexpected provider response"))
    assert diag.failure_class == "unknown"
    assert diag.recoverable is False
    assert diag.auto_retry_readonly is False


def test_format_diagnostic_for_planner_shape_and_details():
    diag = Diagnostic("unknown", True, False, False, "summary", "hint", details={"key": "value"})
    payload = format_diagnostic_for_planner(diag)
    assert list(payload) == ["class", "recoverable", "summary", "hint", "details"]
    assert payload["class"] == "unknown"
    assert payload["recoverable"] is True
    assert payload["summary"] == "summary"
    assert payload["hint"] == "hint"
    assert payload["details"] == {"key": "value"}
    json.dumps(payload)


def test_format_diagnostic_for_planner_is_bounded_for_maximal_strings_and_huge_details():
    details = {f"key{i}": "x" * 1000 for i in range(100)}
    diag = Diagnostic("transient_timeout", True, True, False, "s" * 300, "h" * 500, details=details)
    payload = format_diagnostic_for_planner(diag)
    assert serialized_size(payload) <= 900
    json.dumps(payload)


def test_format_diagnostic_for_planner_clips_long_detail_strings_before_dropping_details():
    diag = Diagnostic(
        "unknown",
        True,
        False,
        False,
        "summary",
        "hint",
        details={"long": "x" * 1000},
    )
    payload = format_diagnostic_for_planner(diag)
    assert serialized_size(payload) <= 900
    assert payload["details"]
    assert len(payload["details"]["long"]) <= 240


def test_format_diagnostic_for_planner_handles_circular_and_nonserializable_details():
    details = {"object": object(), "infinity": float("inf")}
    details["self"] = details
    diag = Diagnostic("unknown", True, False, False, "summary", "hint", details=details)
    payload = format_diagnostic_for_planner(diag)
    encoded = json.dumps(payload)
    assert encoded
    assert serialized_size(payload) <= 900
