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
_EXTENDED_DIAGNOSIS_CLASSES = DIAGNOSIS_CLASSES + ("compute_expression",)

_SUMMARY_LIMIT = 300
_HINT_LIMIT = 500
_FORMAT_LIMIT = 899
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_RETRYABLE_ACTION_TYPES = frozenset({"run_step", "call_action"})
_EXTERNAL_STATUS_CODES = frozenset({403, 429, 451})
_STRONG_MUTATION_SIGNAL_KEYS = frozenset({
    "action_mutated",
    "mutated",
})
_PASSIVE_BROWSER_SIDE_EFFECT_KEYS = frozenset({
    "cookie_change",
    "cookies_changed",
    "storage_change",
    "local_storage_change",
    "session_storage_change",
})
_PASSIVE_BROWSER_SIDE_EFFECT_KINDS = _PASSIVE_BROWSER_SIDE_EFFECT_KEYS | frozenset({
    "cookie_read",
    "cookies_read",
    "storage_read",
    "local_storage_read",
    "session_storage_read",
})
_AUDIT_INCOMPLETE_KEYS = frozenset({
    "requests_lost",
    "requests_truncated",
    "audit_incomplete",
    "request_audit_incomplete",
    "request_audit_error",
    "requests_error",
    "network_audit_incomplete",
    "network_audit_lost",
})
_BLOCK_FLAG_KEYS = (
    "blocked_reason",
    "external_block",
    "robots_disallowed",
    "captcha_detected",
)
_STATUS_CODE_KEYS = ("http_status", "status_code")
_UNTRUSTED_OBSERVATION_LIMIT = 500
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_.\-$]{1,64}$")
_HOSTNAME_RE = re.compile(r"^[a-z0-9.-]{1,128}$")
_SAFE_REF_RE = re.compile(r"^@?[A-Za-z0-9_.\-$]{1,64}(?:\[[0-9]{1,6}\]){0,4}$")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]+")
_URL_TOKEN_RE = re.compile(
    r"(?:\bhttps?://|\bwww\.)[^\s()\[\]{}<>\"']+"
    r"|(?<!\w)/[^\s()\[\]{}<>\"']+"
    r"|\b(?:localhost|(?:[a-z0-9-]+\.)+[a-z0-9-]+)(?::\d{1,5})?(?=[/?])[^\s()\[\]{}<>\"']*"
    r"|\b(?:localhost|(?:[a-z0-9-]+\.)+[a-z0-9-]+):\d{1,5}\b",
    re.IGNORECASE,
)
_FINISH_KINDS = frozenset({
    "resolution_error",
    "no_ok_leaf",
    "ungrounded_literal",
    "subject_mismatch",
    "membership_mismatch",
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


def _strip_control_chars(text: Any) -> str:
    return _CONTROL_CHARS_RE.sub(" ", "" if text is None else str(text))


def _clean_untrusted_text(text: Any, limit: int = _UNTRUSTED_OBSERVATION_LIMIT) -> str:
    cleaned = " ".join(_strip_control_chars(text).split())
    return _clip(cleaned, limit)


def _safe_identifier(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if _IDENTIFIER_RE.fullmatch(text) else None


def _safe_hostname(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if _HOSTNAME_RE.fullmatch(text) else None


def _safe_ref_token(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if _SAFE_REF_RE.fullmatch(text) else None


def _safe_tokens(values: list[str] | None, limit: int) -> list[str]:
    out: list[str] = []
    for value in values or []:
        safe = _safe_ref_token(value)
        if safe is not None:
            out.append(safe)
        if len(out) >= limit:
            break
    return out


def _strip_urls(text: str) -> str:
    return _URL_TOKEN_RE.sub(" ", text)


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
        if self.failure_class not in _EXTENDED_DIAGNOSIS_CLASSES:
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


def _refs(values: list[str] | None, limit: int) -> list[str]:
    return _safe_tokens(values, limit)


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
            summary="finish refused: no successful verified leaf evidence",
            repair_hint=(
                "Execute a verified leaf step and wait for a successful verified receipt before calling finish; "
                "do not finish from memory or unverified evidence."
            ),
            details=_with_untrusted_observation({"kind": kind}, reason),
        )

    paths = _refs(bad_paths, 6)
    refs = _refs(available_refs, 8)
    details: dict[str, Any] = _with_untrusted_observation({"kind": kind}, reason)
    if bad_paths is not None:
        details["bad_paths"] = _safe_tokens(bad_paths, 12)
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
            summary="finish result contains literal or ungrounded values",
            repair_hint=(
                f"At {path_text}, use @<step>.output... or compute derived labels/values from verified outputs; "
                "never retype literals. Reference @calc.output in finish.result. Use grounded IfExp (ternary) "
                "('label_a' if cond else 'label_b', exact goal-quoted labels), date_iso(x), "
                "re_extract(x, pattern), ascii_hex(x), or split(x, ' ')[0]. "
                f"Refs: {refs_text}."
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
            summary="finish result reference could not be resolved",
            repair_hint=(
                "Fix the @ref path in the finish result so it points at a successful verified leaf output or "
                f"grounded compute result. Available refs: {refs_text}."
            ),
            details=details,
        )

    if kind == "membership_mismatch":
        return Diagnostic(
            failure_class="finish_wiring",
            recoverable=True,
            auto_retry_readonly=False,
            fast_fail_external=False,
            summary="finish result depends on wrong-category collection rows",
            repair_hint=(
                "Filter collection rows to the category named by the original goal in a compute step "
                "before aggregation. Do not aggregate rows whose explicit kind is outside that category; "
                f"wrong-category row(s): {', '.join(paths) if paths else 'unknown'}."
            ),
            details=details,
        )

    if kind == "subject_mismatch":
        if subject_mismatch is not None:
            raw_result_path, raw_reference_path, raw_subject = subject_mismatch
            result_path = _safe_ref_token(raw_result_path) or "invalid"
            reference_path = _safe_ref_token(raw_reference_path) or "invalid"
            subject = _safe_identifier(raw_subject) or "invalid"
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
            summary="finish result references a receipt for the wrong subject",
            repair_hint=(
                "Reference the verified receipt for the requested subject instead of the mismatched subject "
                f"container. result_path={result_path}, reference_path={reference_path}, subject={subject}."
            ),
            details=subject_details,
        )

    sources = _safe_tokens(bad_sources, 12)
    bad_details = dict(details)
    bad_details["bad_sources"] = sources
    source_text = ", ".join(sources) if sources else "none supplied"
    return Diagnostic(
        failure_class="finish_wiring",
        recoverable=True,
        auto_retry_readonly=False,
        fast_fail_external=False,
        summary="finish sources are missing or unsuccessful",
        repair_hint=(
            f"Remove or replace invalid finish sources ({source_text}). Include only successful "
            '(status == "ok") action IDs in `sources`.'
        ),
        details=bad_details,
    )


def _error_text(error: str | None, receipt: dict[str, Any]) -> str:
    parts: list[str] = []
    if error is not None:
        parts.append(str(error))
    value = receipt.get("error")
    if isinstance(value, str) and value:
        parts.append(value)
    errors = receipt.get("errors")
    if isinstance(errors, (list, tuple)):
        parts.extend(str(item)[:4000] for item in errors[:12] if item is not None)
    elif isinstance(errors, str) and errors:
        parts.append(errors[:4000])
    return _strip_urls(" ".join(parts)).casefold()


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


def _request_entry_failure(entry: Any) -> str | None:
    if isinstance(entry, dict):
        method = entry.get("method")
        url = entry.get("url")
    elif isinstance(entry, (list, tuple)):
        if len(entry) < 2:
            return "malformed_request"
        method = entry[0]
        url = entry[1]
    else:
        return "malformed_request"
    if not isinstance(url, str) or not url.strip():
        return "malformed_request"
    if not isinstance(method, str):
        return "malformed_request"
    if method.strip().upper() not in _SAFE_METHODS:
        return "unsafe_method"
    return None


def _request_audit_failure(sources: tuple[dict[str, Any], ...], *, require_present: bool) -> str | None:
    saw_explicit_audit = False
    for source in sources:
        if "requests" not in source:
            continue
        requests = source.get("requests")
        if requests is None:
            return "missing_request_audit"
        if not isinstance(requests, (list, tuple)):
            return "malformed_request"
        saw_explicit_audit = True
        for entry in requests:
            failure = _request_entry_failure(entry)
            if failure is not None:
                return failure
    if require_present and not saw_explicit_audit:
        return "missing_request_audit"
    return None


def _passive_browser_side_effect(effect: Any) -> bool:
    if not isinstance(effect, dict):
        return False
    kind = str(effect.get("kind") or "").strip().casefold().replace("-", "_").replace(" ", "_")
    return kind in _PASSIVE_BROWSER_SIDE_EFFECT_KINDS


def _browser_side_effect_signals(sources: tuple[dict[str, Any], ...]) -> tuple[bool, bool]:
    saw_signal = False
    for source in sources:
        if any(source.get(key) for key in _PASSIVE_BROWSER_SIDE_EFFECT_KEYS):
            saw_signal = True
        for key in ("side_effects", "mutations"):
            effects = source.get(key)
            if not effects:
                continue
            saw_signal = True
            if not isinstance(effects, (list, tuple)):
                return True, False
            if any(not _passive_browser_side_effect(effect) for effect in effects):
                return True, False
    return saw_signal, True


def is_receipt_audit_clean_readonly(
    raw_receipt: dict[str, Any] | None,
    *,
    expected_effect: str = "read_only",
    task_kind: str = "extract_value",
    action_type: str | None = None,
    require_leaf_action_type: bool = False,
    allow_passive_browser_side_effects: bool = False,
    allow_script_actions: bool = False,
) -> tuple[bool, str]:
    if require_leaf_action_type and action_type not in _RETRYABLE_ACTION_TYPES:
        return False, "non_leaf_action_type"
    if expected_effect != "read_only" or str(task_kind).casefold() == "mutate":
        return False, "non_readonly_spec"
    if not isinstance(raw_receipt, dict):
        return False, "missing_raw_receipt"

    evidence = raw_receipt.get("evidence")
    sources = (raw_receipt, evidence) if isinstance(evidence, dict) else (raw_receipt,)
    for source in sources:
        for effect_key in ("effect_class", "effect"):
            if effect_key in source and source.get(effect_key) is not None:
                if str(source.get(effect_key)).casefold() != "read_only":
                    return False, "effect_mismatch"
        if source.get("effect_mismatch"):
            return False, "effect_mismatch"
        if "task_kind" in source and str(source.get("task_kind")).casefold() == "mutate":
            return False, "mutating_task_kind"

    side_effect_signals, side_effects_all_passive = _browser_side_effect_signals(sources)
    pre_dispatch = raw_receipt.get("dispatched") is False or raw_receipt.get("pre_dispatch") is True
    require_request_audit = not pre_dispatch or (allow_passive_browser_side_effects and side_effect_signals)
    request_failure = _request_audit_failure(sources, require_present=require_request_audit)
    if request_failure is not None:
        return False, request_failure

    for source in sources:
        if any(source.get(key) for key in _AUDIT_INCOMPLETE_KEYS):
            return False, "audit_incomplete"
        if source.get("audit_complete") is False or source.get("request_audit_complete") is False:
            return False, "audit_incomplete"

    for source in sources:
        if not allow_script_actions and source.get("script_actions"):
            return False, "mutation_signal"
        if any(source.get(key) for key in _STRONG_MUTATION_SIGNAL_KEYS):
            return False, "mutation_signal"

    if side_effect_signals and (not allow_passive_browser_side_effects or not side_effects_all_passive):
        return False, "mutation_signal"
    return True, "clean_readonly"


def _clean_readonly_retry_allowed(
    action_type: str,
    receipt: dict[str, Any],
    effect_class: str,
    task_kind: str,
) -> bool:
    return is_receipt_audit_clean_readonly(
        receipt,
        expected_effect=effect_class,
        task_kind=task_kind,
        action_type=action_type,
        require_leaf_action_type=True,
    )[0]


def _structured_status_code(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and re.fullmatch(r"\d{3}", value.strip()):
        return int(value.strip())
    return None


def _structured_external_block(receipt: dict[str, Any]) -> bool:
    evidence = receipt.get("evidence")
    sources = (receipt, evidence) if isinstance(evidence, dict) else (receipt,)
    if str(receipt.get("status") or "").casefold() == "external" or receipt.get("external") is True:
        return True
    for source in sources:
        if any(source.get(key) for key in _BLOCK_FLAG_KEYS):
            return True
        for key in _STATUS_CODE_KEYS:
            if _structured_status_code(source.get(key)) in _EXTERNAL_STATUS_CODES:
                return True
    return False


def _normalized_absence_text(value: Any) -> str:
    return " ".join(str(value or "").strip().casefold().replace("_", " ").replace("-", " ").split())


def _simple_absence_text(value: Any) -> bool:
    return _normalized_absence_text(value) in {
        "not found",
        "absent",
        "target absent",
        "item absent",
        "entity absent",
    }


def _reason_confirms_target_absence(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    return _normalized_absence_text(value) in {
        "target absent",
        "not found verified",
        "absence verified",
        "verified absent",
        "verified not found",
        "verified target absent",
        "verified target absence",
        "target absent verified",
        "target absence verified",
    }


def _output_shows_target_absence(output: Any) -> bool:
    if isinstance(output, (list, tuple)) and not output:
        return True
    if not isinstance(output, dict):
        return False
    status = _normalized_absence_text(output.get("status"))
    if status in {"not found", "absent", "target absent"}:
        return True
    if output.get("found") is False or output.get("exists") is False or output.get("present") is False:
        return True
    return any(isinstance(output.get(key), list) and not output[key] for key in ("records", "items", "results"))


def _verified_target_absence(receipt: dict[str, Any]) -> bool:
    if receipt.get("verified") is not True:
        return False
    evidence = receipt.get("evidence")
    sources = (receipt, evidence) if isinstance(evidence, dict) else (receipt,)
    for source in sources:
        if any(
            source.get(key) is True
            for key in ("absence_verified", "target_absence_verified", "verified_absence", "target_absent")
        ):
            return True
        if any(_reason_confirms_target_absence(source.get(key)) for key in ("reason", "absence_reason", "status_reason")):
            return True
    if _simple_absence_text(receipt.get("status")):
        return True
    if any(_simple_absence_text(source.get(key)) for source in sources for key in ("reason", "absence_reason", "status_reason")):
        return True
    return _output_shows_target_absence(receipt.get("output"))


def _action_details(
    action_type: str,
    action_id: str | None,
    host: str | None,
) -> dict[str, Any]:
    safe_action_type = _safe_identifier(action_type)
    details: dict[str, Any] = {"action_type": safe_action_type or "invalid"}
    safe_action_id = _safe_identifier(action_id)
    safe_host = _safe_hostname(host)
    if safe_action_id is not None:
        details["action_id"] = safe_action_id
    if safe_host is not None:
        details["host"] = safe_host
    return details


def _primary_error_observation(error: str | None, receipt: dict[str, Any]) -> Any:
    if error is not None and str(error).strip():
        return error
    receipt_error = receipt.get("error")
    if isinstance(receipt_error, str) and receipt_error.strip():
        return receipt_error
    errors = receipt.get("errors")
    if isinstance(errors, (list, tuple)):
        return next((item for item in errors if item is not None and str(item).strip()), None)
    if isinstance(errors, str) and errors.strip():
        return errors
    return None


def _with_untrusted_observation(details: dict[str, Any], observation: Any) -> dict[str, Any]:
    cleaned = _clean_untrusted_text(observation)
    if cleaned:
        details["untrusted_observation"] = cleaned
    return details


def diagnose_compute_dependency_skip(
    action_type: str,
    action_id: str | None,
    failed_compute_id: str | None,
) -> Diagnostic:
    """Diagnostic for work skipped because an upstream deterministic compute failed."""
    details = _action_details(action_type, action_id, None)
    safe_dependency = _safe_identifier(failed_compute_id)
    if safe_dependency is not None:
        details["failed_compute_id"] = safe_dependency
    target = f"compute action {safe_dependency!r}" if safe_dependency is not None else "the failed compute action"
    return Diagnostic(
        failure_class="compute_expression",
        recoverable=True,
        auto_retry_readonly=False,
        fast_fail_external=False,
        summary="action skipped because an upstream compute dependency failed",
        repair_hint=(
            f"Do not reference the failed output of {target}. Repair the expression in a fresh compute "
            "action with a new ID, make downstream actions depend on that replacement, and only then retry "
            "this work with a fresh action ID."
        ),
        details=details,
    )


def diagnose_action_failure(
    action_type: str,
    error: str | None,
    *,
    receipt: dict[str, Any] | None = None,
    raw_receipt: dict[str, Any] | None = None,
    effect_class: str = "read_only",
    task_kind: str = "extract_value",
    action_id: str | None = None,
    host: str | None = None,
) -> Diagnostic:
    receipt_dict = receipt if isinstance(receipt, dict) else {}
    audit_receipt = receipt if raw_receipt is None else raw_receipt
    structured_receipt = raw_receipt if isinstance(raw_receipt, dict) else receipt_dict
    retry_allowed = is_receipt_audit_clean_readonly(
        audit_receipt,
        expected_effect=effect_class,
        task_kind=task_kind,
        action_type=action_type,
        require_leaf_action_type=True,
    )[0]
    err = _error_text(error, receipt_dict)
    status = str(receipt_dict.get("status") or "").casefold()
    details = _with_untrusted_observation(
        _action_details(action_type, action_id, host),
        _primary_error_observation(error, receipt_dict),
    )

    if action_type == "compute" and not _has_timeout_signal(err):
        return Diagnostic(
            failure_class="compute_expression",
            recoverable=True,
            auto_retry_readonly=False,
            fast_fail_external=False,
            summary="compute expression could not be evaluated safely",
            repair_hint=(
                "Use a fresh compute action ID; do not reference the failed compute output. Rewrite the "
                "expression using only the supported functions len, sum, min, max, sorted, round, abs, int "
                "(including int(s, base)), float, str, bool, list, pluck, where, first, join, get, replace, "
                "lower, upper, strip, split, any, all, zip, enumerate, date_iso, date_diff_days, parse_date, "
                "fromisoformat, strptime, days_between. For optional fields "
                "write get(row, \"price\", None), not row.get(\"price\"); use field-path strings rather than "
                "methods or comprehensions."
            ),
            details=details,
        )

    robots_disallowed = "robots.txt" in err and any(
        marker in err for marker in ("disallow", "blocked", "denied")
    )
    external_mentioned = _has_any(err, _EXTERNAL_NEEDLES) or robots_disallowed or any(
        _has_status_code(err, str(code)) for code in _EXTERNAL_STATUS_CODES
    )
    if _structured_external_block(structured_receipt) or external_mentioned:
        return Diagnostic(
            failure_class="external_block",
            recoverable=False,
            auto_retry_readonly=False,
            fast_fail_external=True,
            summary="action blocked by an external access control or bot-mitigation system",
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
            summary="action requires authentication",
            repair_hint=(
                "Do not retry without explicit caller-granted authentication. Report that sign-in is required, "
                "or use a granted authenticated state if one exists."
            ),
            details=details,
        )

    if action_type == "call_action" and _has_any(err, _UNPARAMETERISABLE_NEEDLES):
        safe_action_id = _safe_identifier(action_id)
        target = f"action_id {safe_action_id!r}" if safe_action_id is not None else "the same action_id"
        return Diagnostic(
            failure_class="unparameterisable_action",
            recoverable=True,
            auto_retry_readonly=False,
            fast_fail_external=False,
            summary="stored action cannot be parameterised for this call",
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
            output_details["observed_output_keys"] = [
                safe_key for key in output.keys() if (safe_key := _safe_identifier(key)) is not None
            ]
        return Diagnostic(
            failure_class="output_contract_mismatch",
            recoverable=True,
            auto_retry_readonly=False,
            fast_fail_external=False,
            summary="action output does not satisfy its contract",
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
            summary="action hit a transient timeout or temporary service failure",
            repair_hint=(
                "If the action is strictly read-only with a complete audit, one retry is allowed; otherwise "
                "change the evidence path. Never auto-retry writes, unaudited requests, or non-read-only effects."
            ),
            details=details,
        )

    if _verified_target_absence(structured_receipt):
        return Diagnostic(
            failure_class="not_found",
            recoverable=False,
            auto_retry_readonly=False,
            fast_fail_external=False,
            summary="requested item was not found on the verified page",
            repair_hint=(
                "Treat the item as absent on the verified page: abstain or report not_found cleanly rather than "
                "guessing or repeating the same lookup."
            ),
            details=details,
        )

    if _has_any(err, ("selector not found", "locator not found", "element not found")):
        return Diagnostic(
            failure_class="unknown",
            recoverable=True,
            auto_retry_readonly=False,
            fast_fail_external=False,
            summary="lookup failed before target absence was verified",
            repair_hint=(
                "Do not report the target item absent from this unverified lookup failure; try another query "
                "or evidence path, or verify the page state before reporting absence."
            ),
            details=details,
        )

    return Diagnostic(
        failure_class="unknown",
        recoverable=True,
        auto_retry_readonly=False,
        fast_fail_external=False,
        summary="action failed for an unclassified reason",
        repair_hint=(
            "Change approach rather than repeating the identical action; gather a smaller verified observation "
            "or abstain if no evidence path remains."
        ),
        details=details,
    )


def _word_present(text: str, word: str) -> bool:
    return re.search(rf"\b{re.escape(word)}\b", text, re.IGNORECASE) is not None


def _planner_error_details(error: Exception) -> dict[str, Any]:
    class_name = type(error).__name__
    details = {"error_type": _safe_identifier(class_name) or "Exception"}
    return _with_untrusted_observation(details, str(error))


def diagnose_planner_error(error: Exception) -> Diagnostic:
    message = str(error)
    class_name = type(error).__name__
    text = f"{class_name} {message}".casefold()
    details = _planner_error_details(error)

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
            summary="planner budget or utilization cap stopped the run",
            repair_hint=(
                "Do not retry the same planner call in this run; reduce scope or surface the budget stop to the caller."
            ),
            details=details,
        )

    if "toolusedetected" in text or "tool use detected" in text:
        return Diagnostic(
            failure_class="unknown",
            recoverable=False,
            auto_retry_readonly=False,
            fast_fail_external=False,
            summary="planner attempted disallowed tool use",
            repair_hint="Do not retry tool use; require a plain structured planner response or stop the run.",
            details=details,
        )

    if "plannererror" in text or "malformed json" in text or "invalid action schema" in text:
        return Diagnostic(
            failure_class="finish_wiring",
            recoverable=True,
            auto_retry_readonly=False,
            fast_fail_external=False,
            summary="planner emitted malformed JSON or an invalid action schema",
            repair_hint=(
                "Ask the planner for exactly one valid JSON action object using the declared schema; do not execute "
                "partially parsed actions."
            ),
            details=details,
        )

    if "rate limit" in text or _has_status_code(text, "429"):
        return Diagnostic(
            failure_class="external_block",
            recoverable=False,
            auto_retry_readonly=False,
            fast_fail_external=True,
            summary="planner provider rate limited the call",
            repair_hint="Stop this run's planner path and report the external rate limit; do not retry immediately.",
            details=details,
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
            summary="planner provider authentication or quota check failed",
            repair_hint=(
                "Do not retry the planner call until valid authentication or quota is available; surface the "
                "authentication requirement to the caller."
            ),
            details=details,
        )

    if _has_timeout_signal(text):
        unaudited_timeout = bool(getattr(error, "unaudited", False)) or getattr(error, "retryable", None) is False
        timeout_details = dict(details)
        if unaudited_timeout:
            timeout_details["unaudited_timeout"] = True
        return Diagnostic(
            failure_class="transient_timeout",
            recoverable=not unaudited_timeout,
            auto_retry_readonly=not unaudited_timeout,
            fast_fail_external=False,
            summary="planner call hit a transient timeout or temporary service failure",
            repair_hint=(
                "Do not retry an unaudited planner timeout; surface the failure or start a fresh audited call."
                if unaudited_timeout
                else "Retry the planner call once with the same read-only planning request, or reduce the request size "
                "if the timeout repeats."
            ),
            details=timeout_details,
        )

    return Diagnostic(
        failure_class="unknown",
        recoverable=False,
        auto_retry_readonly=False,
        fast_fail_external=False,
        summary="planner call failed for an unclassified reason",
        repair_hint=(
            "Do not repeat the identical planner call blindly; change the planning input or stop with an "
            "unclassified failure if no safer path remains."
        ),
        details=details,
    )


def _clip_json_strings(value: Any, limit: int) -> Any:
    if isinstance(value, str):
        return _clip(" ".join(_strip_control_chars(value).split()), limit)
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
    untrusted_observation: str = "",
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "class": diag.failure_class,
        "recoverable": diag.recoverable,
        "summary": summary,
        "hint": hint,
    }
    if untrusted_observation:
        payload["untrusted_observation"] = untrusted_observation
    payload["details"] = details
    return payload


def _serialized_size(payload: dict[str, Any]) -> int:
    return len(json.dumps(payload, ensure_ascii=True))


def _extract_untrusted_observation(details: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in ("untrusted_observation", "raw_error", "error"):
        if key not in details:
            continue
        cleaned = _clean_untrusted_text(details.pop(key))
        if cleaned and cleaned not in parts:
            parts.append(cleaned)
    return _clip(" | ".join(parts), _UNTRUSTED_OBSERVATION_LIMIT)


def format_diagnostic_for_planner(diag: Diagnostic) -> dict[str, Any]:
    raw_details = _jsonable(diag.details)
    untrusted_observation = _extract_untrusted_observation(raw_details)
    detail_variants = [
        _clip_json_strings(raw_details, 240),
        _clip_json_strings(raw_details, 120),
        _clip_json_strings(raw_details, 60),
    ]
    text_variants = (
        (300, 500, 240),
        (240, 360, 180),
        (180, 280, 140),
        (120, 200, 100),
        (80, 160, 80),
        (60, 120, 60),
        (40, 80, 40),
    )
    for details in detail_variants:
        for summary_limit, hint_limit, observation_limit in text_variants:
            payload = _planner_payload(
                diag,
                _clip(" ".join(_strip_control_chars(diag.summary).split()), summary_limit),
                _clip(" ".join(_strip_control_chars(diag.repair_hint).split()), hint_limit),
                details,
                _clip(untrusted_observation, observation_limit),
            )
            if _serialized_size(payload) <= _FORMAT_LIMIT:
                return payload
    for summary_limit, hint_limit, observation_limit in text_variants:
        payload = _planner_payload(
            diag,
            _clip(" ".join(_strip_control_chars(diag.summary).split()), summary_limit),
            _clip(" ".join(_strip_control_chars(diag.repair_hint).split()), hint_limit),
            {},
            _clip(untrusted_observation, observation_limit),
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
    "is_receipt_audit_clean_readonly",
]
