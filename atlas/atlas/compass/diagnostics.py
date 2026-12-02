"""Deterministic failure diagnostics and bounded recovery metadata for Compass."""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from typing import Any

DIAGNOSIS_CLASSES = (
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

_SUMMARY_LIMIT = 300
_HINT_LIMIT = 500
_FORMAT_LIMIT = 899
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_RETRYABLE_ACTION_TYPES = frozenset({"run_step", "call_action"})
_FINISH_KINDS = frozenset({
    "resolution_error",
    "no_ok_leaf",
    "ungrounded_literal",
    "subject_mismatch",
    "bad_sources",
})

_EXTERNAL_NEEDLES = (
    "bot challenge",
    "just a moment",
    "cloudflare",
    "captcha",
    "access denied",
    "blocked by",
)
_AUTH_NEEDLES = (
    "sign_in_required",
    "auth_expired",
    "auth_required",
    "login required",
    "sign in required",
    "sign-in required",
    "authentication required",
    "not logged in",
)
_UNPARAMETERISABLE_NEEDLES = (
    "not parameterisable",
    "unambiguous substitution",
    "unknown action",
    "action not found",
    "missing required param",
    "unexpected param",
    "param mismatch",
)
_OUTPUT_CONTRACT_NEEDLES = (
    "output contract",
    "missing required key",
    "unexpected key",
    "schema",
    "not a dict",
    "type mismatch",
)
_TIMEOUT_STRONG_NEEDLES = (
    "calltimedout",
    "_clitimedout",
    "read operation timed out",
    "connection reset",
    "temporarily unavailable",
)
_NOT_FOUND_NEEDLES = (
    "not found",
    "no such",
    "does not exist",
    "doesn't exist",
    "absent from the page",
    "item is absent",
    "entity absent",
    "no matching",
    "no results",
    "0 results",
    "zero results",
)
_BUDGET_EXHAUSTION_RE = re.compile(
    r"\b(?:time|run|wall(?:-|\s)?clock\s+)?budget\b[^.;\n]*\b(?:exhausted|exceeded|expired)\b",
    re.IGNORECASE,
)


def _clip(text: Any, limit: int) -> str:
    value = "" if text is None else str(text)
    if len(value) <= limit:
        return value
    if limit <= 3:
        return value[:limit]
    return value[: limit - 3].rstrip() + "..."


def _jsonable(value: Any, depth: int = 0) -> Any:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if depth > 12:
        return str(value)
    if isinstance(value, dict):
        return {str(key): _jsonable(item, depth + 1) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item, depth + 1) for item in value]
    if isinstance(value, (set, frozenset)):
        return [_jsonable(item, depth + 1) for item in sorted(value, key=repr)]
    try:
        return str(value)
    except Exception:
        return f"<{type(value).__name__}>"


@dataclass(frozen=True)
class Diagnostic:
    failure_class: str
    recoverable: bool
    auto_retry_readonly: bool
    fast_fail_external: bool
    summary: str
    repair_hint: str
    details: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.failure_class not in DIAGNOSIS_CLASSES:
            raise ValueError(f"unknown failure_class {self.failure_class!r}")
        object.__setattr__(self, "summary", _clip(self.summary, _SUMMARY_LIMIT))
        object.__setattr__(self, "repair_hint", _clip(self.repair_hint, _HINT_LIMIT))
        if self.details is None:
            object.__setattr__(self, "details", {})
        elif not isinstance(self.details, dict):
            raise TypeError("details must be a dict")
        else:
            object.__setattr__(self, "details", dict(self.details))

    def to_dict(self) -> dict[str, Any]:
        return {
            "failure_class": self.failure_class,
            "recoverable": self.recoverable,
            "auto_retry_readonly": self.auto_retry_readonly,
            "fast_fail_external": self.fast_fail_external,
            "summary": self.summary,
            "repair_hint": self.repair_hint,
            "details": _jsonable(self.details),
        }


def _summary(reason: str | None, fallback: str) -> str:
    text = str(reason).strip() if reason else fallback
    return _clip(text or fallback, _SUMMARY_LIMIT)


def _refs(values: list[str] | None, limit: int) -> list[str]:
    return [str(value) for value in (values or [])[:limit]]


def diagnose_finish_refusal(
    kind: str,
    reason: str,
    *,
    bad_paths: list[str] | None = None,
    bad_sources: list[str] | None = None,
    available_refs: list[str] | None = None,
    has_ok_leaf: bool = True,
    subject_mismatch: tuple[str, str, str] | None = None,
) -> Diagnostic:
    if kind not in _FINISH_KINDS:
        raise ValueError(f"unsupported finish refusal kind {kind!r}")

    if kind == "no_ok_leaf" or not has_ok_leaf:
        return Diagnostic(
            failure_class="no_leaf_evidence",
            recoverable=True,
            auto_retry_readonly=False,
            fast_fail_external=False,
            summary=_summary(reason, "finish refused: no successful verified leaf evidence"),
            repair_hint=(
                "Execute a verified leaf step and wait for a successful verified receipt before calling finish; "
                "do not finish from memory or unverified evidence."
            ),
            details={"kind": kind},
        )

    paths = _refs(bad_paths, 6)
    refs = _refs(available_refs, 8)
    details: dict[str, Any] = {"kind": kind}
    if bad_paths is not None:
        details["bad_paths"] = [str(path) for path in bad_paths]
    if refs:
        details["available_refs"] = refs

    if kind == "ungrounded_literal":
        path_text = ", ".join(paths) if paths else "$"
        refs_text = ", ".join(refs) if refs else "none available"
        return Diagnostic(
            failure_class="finish_wiring",
            recoverable=True,
            auto_retry_readonly=False,
            fast_fail_external=False,
            summary=_summary(reason, "finish result contains literal or ungrounded values"),
            repair_hint=(
                f"Replace the raw literal value(s) at {path_text} with @<step>.output... references or a compute "
                "action over verified leaf outputs. Available refs: "
                f"{refs_text}."
            ),
            details=details,
        )

    if kind == "resolution_error":
        refs_text = ", ".join(refs) if refs else "none available"
        return Diagnostic(
            failure_class="finish_wiring",
            recoverable=True,
            auto_retry_readonly=False,
            fast_fail_external=False,
            summary=_summary(reason, "finish result reference could not be resolved"),
            repair_hint=(
                "Fix the @ref path in the finish result so it points at a successful verified leaf output or "
                f"grounded compute result. Available refs: {refs_text}."
            ),
            details=details,
        )

    if kind == "subject_mismatch":
        if subject_mismatch is not None:
            result_path, reference_path, subject = (str(part) for part in subject_mismatch)
        else:
            result_path = reference_path = subject = "unknown"
        subject_details = dict(details)
        subject_details.update({
            "result_path": result_path,
            "reference_path": reference_path,
            "subject": subject,
        })
        return Diagnostic(
            failure_class="finish_wiring",
            recoverable=True,
            auto_retry_readonly=False,
            fast_fail_external=False,
            summary=_summary(reason, "finish result references a receipt for the wrong subject"),
            repair_hint=(
                "Reference the verified receipt for the requested subject instead of the mismatched subject "
                f"container. result_path={result_path}, reference_path={reference_path}, subject={subject}."
            ),
            details=subject_details,
        )

    sources = [str(source) for source in (bad_sources or [])]
    bad_details = dict(details)
    bad_details["bad_sources"] = sources
    source_text = ", ".join(sources) if sources else "none supplied"
    return Diagnostic(
        failure_class="finish_wiring",
        recoverable=True,
        auto_retry_readonly=False,
        fast_fail_external=False,
        summary=_summary(reason, "finish sources are missing or unsuccessful"),
        repair_hint=(
            f"Remove or replace invalid finish sources ({source_text}). Include only successful "
            '(status == "ok") action IDs in `sources`.'
        ),
        details=bad_details,
    )


def _add_errorish_text(parts: list[str], mapping: dict[str, Any]) -> None:
    for key in ("error", "message", "reason"):
        value = mapping.get(key)
        if isinstance(value, str) and value:
            parts.append(value)
    errors = mapping.get("errors")
    if isinstance(errors, (list, tuple)):
        parts.extend(str(item) for item in errors[:12] if item is not None)
    elif isinstance(errors, str) and errors:
        parts.append(errors)


def _error_text(error: str | None, receipt: dict[str, Any]) -> str:
    parts: list[str] = []
    if error is not None:
        parts.append(str(error))
    _add_errorish_text(parts, receipt)
    evidence = receipt.get("evidence")
    if isinstance(evidence, dict):
        _add_errorish_text(parts, evidence)
    return " ".join(parts).casefold()


def _receipt_blob(receipt: dict[str, Any]) -> str:
    if not receipt:
        return ""
    try:
        text = json.dumps(receipt, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        text = repr(receipt)
    return text[:20000].casefold()


def _has_any(text: str, needles: tuple[str, ...]) -> bool:
    return any(needle in text for needle in needles)


def _has_status_code(text: str, code: str) -> bool:
    return re.search(rf"(?<!\d){re.escape(code)}(?!\d)", text) is not None


def _has_timeout_signal(text: str) -> bool:
    if _BUDGET_EXHAUSTION_RE.search(text):
        return False
    if _has_any(text, _TIMEOUT_STRONG_NEEDLES):
        return True
    if any(_has_status_code(text, code) for code in ("502", "503", "504")):
        return True
    if "timed out" in text or "timeout" in text:
        return True
    return False


def _requests_have_unsafe_method(requests: Any) -> bool:
    if requests is None:
        return False
    if not isinstance(requests, (list, tuple)):
        return True
    for request in requests:
        if isinstance(request, dict):
            method = request.get("method")
        elif isinstance(request, (list, tuple)) and request:
            method = request[0]
        else:
            return True
        if not isinstance(method, str) or method.strip().upper() not in _SAFE_METHODS:
            return True
    return False


def _clean_readonly_retry_allowed(
    action_type: str,
    receipt: dict[str, Any],
    effect_class: str,
    task_kind: str,
) -> bool:
    if action_type not in _RETRYABLE_ACTION_TYPES:
        return False
    if effect_class != "read_only" or str(task_kind).casefold() == "mutate":
        return False
    evidence = receipt.get("evidence") if isinstance(receipt.get("evidence"), dict) else {}
    for source in (receipt, evidence):
        if source.get("script_actions"):
            return False
        if (
            source.get("requests_lost")
            or source.get("requests_truncated")
            or source.get("audit_incomplete")
            or source.get("request_audit_incomplete")
            or source.get("request_audit_error")
            or source.get("requests_error")
        ):
            return False
    if _requests_have_unsafe_method(receipt.get("requests")):
        return False
    if _requests_have_unsafe_method(evidence.get("requests")):
        return False
    return True


def _action_details(
    action_type: str,
    action_id: str | None,
    host: str | None,
) -> dict[str, Any]:
    details: dict[str, Any] = {"action_type": str(action_type)}
    if action_id is not None:
        details["action_id"] = str(action_id)
    if host is not None:
        details["host"] = str(host)
    return details


def _summary_with_error(prefix: str, error: str | None) -> str:
    if error is None or not str(error).strip():
        return prefix
    return _clip(f"{prefix}: {str(error).strip()}", _SUMMARY_LIMIT)


def diagnose_action_failure(
    action_type: str,
    error: str | None,
    *,
    receipt: dict[str, Any] | None = None,
    effect_class: str = "read_only",
    task_kind: str = "extract_value",
    action_id: str | None = None,
    host: str | None = None,
) -> Diagnostic:
    receipt_dict = receipt if isinstance(receipt, dict) else {}
    retry_allowed = _clean_readonly_retry_allowed(action_type, receipt_dict, effect_class, task_kind)
    err = _error_text(error, receipt_dict)
    receipt_text = _receipt_blob(receipt_dict)
    all_text = f"{err} {receipt_text}"
    status = str(receipt_dict.get("status") or "").casefold()
    details = _action_details(action_type, action_id, host)

    robots_disallowed = "robots.txt" in all_text and any(
        marker in all_text for marker in ("disallow", "blocked", "denied")
    )
    external_mentioned = _has_any(all_text, _EXTERNAL_NEEDLES) or robots_disallowed or any(
        _has_status_code(all_text, code) for code in ("403", "429")
    )
    if status == "external" or receipt_dict.get("external") is True or external_mentioned:
        return Diagnostic(
            failure_class="external_block",
            recoverable=False,
            auto_retry_readonly=False,
            fast_fail_external=True,
            summary=_summary_with_error("action blocked by an external access control or bot-mitigation system", error),
            repair_hint=(
                "Stop this evidence path and report the external block; do not retry, bypass, or solve the "
                "challenge. Use another allowed evidence path only if one is already available."
            ),
            details=details,
        )

    if status in {"auth_expired", "auth_required", "needs_sign_in"} or _has_any(err, _AUTH_NEEDLES):
        return Diagnostic(
            failure_class="auth_required",
            recoverable=False,
            auto_retry_readonly=False,
            fast_fail_external=False,
            summary=_summary_with_error("action requires authentication", error),
            repair_hint=(
                "Do not retry without explicit caller-granted authentication. Report that sign-in is required, "
                "or use a granted authenticated state if one exists."
            ),
            details=details,
        )

    if action_type == "call_action" and _has_any(err, _UNPARAMETERISABLE_NEEDLES):
        target = f"action_id {str(action_id)!r}" if action_id is not None else "the same action_id"
        return Diagnostic(
            failure_class="unparameterisable_action",
            recoverable=True,
            auto_retry_readonly=False,
            fast_fail_external=False,
            summary=_summary_with_error("stored action cannot be parameterised for this call", error),
            repair_hint=(
                f"Do NOT repeat call_action for {target}; fall back to run_step with an atomic task and explicit "
                "output contract, or inspect available actions and choose a different verified action."
            ),
            details=details,
        )

    if _has_any(err, _OUTPUT_CONTRACT_NEEDLES):
        output_details = dict(details)
        output = receipt_dict.get("output")
        if isinstance(output, dict):
            output_details["observed_output_keys"] = [str(key) for key in output.keys()]
        return Diagnostic(
            failure_class="output_contract_mismatch",
            recoverable=True,
            auto_retry_readonly=False,
            fast_fail_external=False,
            summary=_summary_with_error("action output does not satisfy its contract", error),
            repair_hint=(
                "Change the step output contract or the requested output shape so the returned object satisfies "
                "it exactly, then execute a corrected step; do not repeat the identical action unchanged."
            ),
            details=output_details,
        )

    if _has_timeout_signal(err):
        return Diagnostic(
            failure_class="transient_timeout",
            recoverable=True,
            auto_retry_readonly=retry_allowed,
            fast_fail_external=False,
            summary=_summary_with_error("action hit a transient timeout or temporary service failure", error),
            repair_hint=(
                "If the action is strictly read-only with a complete audit, one retry is allowed; otherwise "
                "change the evidence path. Never auto-retry writes, unaudited requests, or non-read-only effects."
            ),
            details=details,
        )

    if status == "not_found" or _has_any(err, _NOT_FOUND_NEEDLES):
        return Diagnostic(
            failure_class="not_found",
            recoverable=False,
            auto_retry_readonly=False,
            fast_fail_external=False,
            summary=_summary_with_error("requested item was not found on the verified page", error),
            repair_hint=(
                "Treat the item as absent on the verified page: abstain or report not_found cleanly rather than "
                "guessing or repeating the same lookup."
            ),
            details=details,
        )

    return Diagnostic(
        failure_class="unknown",
        recoverable=True,
        auto_retry_readonly=False,
        fast_fail_external=False,
        summary=_summary_with_error("action failed for an unclassified reason", error),
        repair_hint=(
            "Change approach rather than repeating the identical action; gather a smaller verified observation "
            "or abstain if no evidence path remains."
        ),
        details=details,
    )


def _word_present(text: str, word: str) -> bool:
    return re.search(rf"\b{re.escape(word)}\b", text, re.IGNORECASE) is not None


def diagnose_planner_error(error: Exception) -> Diagnostic:
    message = str(error)
    class_name = type(error).__name__
    text = f"{class_name} {message}".casefold()

    if (
        "budgetexceeded" in text
        or _word_present(text, "budget")
        or _word_present(text, "utilization")
        or _word_present(text, "cap")
    ):
        return Diagnostic(
            failure_class="unknown",
            recoverable=False,
            auto_retry_readonly=False,
            fast_fail_external=False,
            summary=_clip(f"planner budget or utilization cap stopped the run: {message}", _SUMMARY_LIMIT),
            repair_hint=(
                "Do not retry the same planner call in this run; reduce scope or surface the budget stop to the caller."
            ),
            details={"error_type": class_name},
        )

    if "toolusedetected" in text or "tool use detected" in text:
        return Diagnostic(
            failure_class="unknown",
            recoverable=False,
            auto_retry_readonly=False,
            fast_fail_external=False,
            summary=_clip(f"planner attempted disallowed tool use: {message}", _SUMMARY_LIMIT),
            repair_hint="Do not retry tool use; require a plain structured planner response or stop the run.",
            details={"error_type": class_name},
        )

    if "plannererror" in text or "malformed json" in text or "invalid action schema" in text:
        return Diagnostic(
            failure_class="finish_wiring",
            recoverable=True,
            auto_retry_readonly=False,
            fast_fail_external=False,
            summary=_clip(f"planner emitted malformed JSON or an invalid action schema: {message}", _SUMMARY_LIMIT),
            repair_hint=(
                "Ask the planner for exactly one valid JSON action object using the declared schema; do not execute "
                "partially parsed actions."
            ),
            details={"error_type": class_name},
        )

    if "rate limit" in text or _has_status_code(text, "429"):
        return Diagnostic(
            failure_class="external_block",
            recoverable=False,
            auto_retry_readonly=False,
            fast_fail_external=True,
            summary=_clip(f"planner provider rate limited the call: {message}", _SUMMARY_LIMIT),
            repair_hint="Stop this run's planner path and report the external rate limit; do not retry immediately.",
            details={"error_type": class_name},
        )

    if (
        "not logged in" in text
        or "subscription" in text
        or "quota" in text
        or _has_status_code(text, "401")
        or _has_status_code(text, "403")
    ):
        return Diagnostic(
            failure_class="auth_required",
            recoverable=False,
            auto_retry_readonly=False,
            fast_fail_external=False,
            summary=_clip(f"planner provider authentication or quota check failed: {message}", _SUMMARY_LIMIT),
            repair_hint=(
                "Do not retry the planner call until valid authentication or quota is available; surface the "
                "authentication requirement to the caller."
            ),
            details={"error_type": class_name},
        )

    if _has_timeout_signal(text):
        return Diagnostic(
            failure_class="transient_timeout",
            recoverable=True,
            auto_retry_readonly=True,
            fast_fail_external=False,
            summary=_clip(f"planner call hit a transient timeout or temporary service failure: {message}", _SUMMARY_LIMIT),
            repair_hint=(
                "Retry the planner call once with the same read-only planning request, or reduce the request size "
                "if the timeout repeats."
            ),
            details={"error_type": class_name},
        )

    return Diagnostic(
        failure_class="unknown",
        recoverable=False,
        auto_retry_readonly=False,
        fast_fail_external=False,
        summary=_clip(f"planner call failed for an unclassified reason: {message}", _SUMMARY_LIMIT),
        repair_hint=(
            "Do not repeat the identical planner call blindly; change the planning input or stop with an "
            "unclassified failure if no safer path remains."
        ),
        details={"error_type": class_name},
    )


def _clip_json_strings(value: Any, limit: int) -> Any:
    if isinstance(value, str):
        return _clip(value, limit)
    if isinstance(value, list):
        return [_clip_json_strings(item, limit) for item in value]
    if isinstance(value, dict):
        return {key: _clip_json_strings(item, limit) for key, item in value.items()}
    return value


def _planner_payload(
    diag: Diagnostic,
    summary: str,
    hint: str,
    details: dict[str, Any],
) -> dict[str, Any]:
    return {
        "class": diag.failure_class,
        "recoverable": diag.recoverable,
        "summary": summary,
        "hint": hint,
        "details": details,
    }


def _serialized_size(payload: dict[str, Any]) -> int:
    return len(json.dumps(payload, ensure_ascii=True))


def format_diagnostic_for_planner(diag: Diagnostic) -> dict[str, Any]:
    raw_details = _jsonable(diag.details)
    detail_variants = [
        _clip_json_strings(raw_details, 240),
        _clip_json_strings(raw_details, 120),
        _clip_json_strings(raw_details, 60),
    ]
    text_variants = (
        (300, 500),
        (240, 360),
        (180, 280),
        (120, 200),
        (80, 160),
        (60, 120),
        (40, 80),
    )
    for details in detail_variants:
        for summary_limit, hint_limit in text_variants:
            payload = _planner_payload(
                diag,
                _clip(diag.summary, summary_limit),
                _clip(diag.repair_hint, hint_limit),
                details,
            )
            if _serialized_size(payload) <= _FORMAT_LIMIT:
                return payload
    for summary_limit, hint_limit in text_variants:
        payload = _planner_payload(
            diag,
            _clip(diag.summary, summary_limit),
            _clip(diag.repair_hint, hint_limit),
            {},
        )
        if _serialized_size(payload) <= _FORMAT_LIMIT:
            return payload
    return _planner_payload(diag, "", "", {})


__all__ = [
    "DIAGNOSIS_CLASSES",
    "Diagnostic",
    "diagnose_action_failure",
    "diagnose_finish_refusal",
    "diagnose_planner_error",
    "format_diagnostic_for_planner",
]
