"""Benchmark integrity validation, zero-call detection, and pre-run preflight checks.

Separates three distinct properties that must never be conflated:
  - ``completed``: all expected tasks/replicates finished with matching task identities across arms,
    matching recorded completion counts/evidence hashes, and no abort.
  - ``valid``: execution actually happened (no zero-call or missing/malformed-telemetry arms, valid non-negative
    finite timings/costs, strict non-negative integer call counts, no contradictory answer states, no about:blank
    or missing/blank answered evidence, no invalid_run rows, non-empty eligible graded cohort, declared arm parity,
    complete provenance consistency, infrastructure failures separated from genuine agent abstentions).
  - ``publishable``: completed, valid, complete clean reproducibility metadata, and zero unresolved infrastructure failures.

Zero paid calls. Supports actions_v1, agent_v1, blind_v1..v4 summaries/jsonl, and compass_first_paired_v1 reports.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import os
import re
import sys
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

# SHA-256 of empty bytes b"".
EMPTY_BYTES_SHA256 = hashlib.sha256(b"").hexdigest()

# Known blank HTML shells often captured when Playwright/Browser Use never navigated past about:blank.
BLANK_HTML_SHA256S = frozenset({
    EMPTY_BYTES_SHA256,
    hashlib.sha256(b"<html><head></head><body></body></html>").hexdigest(),
    hashlib.sha256(b"<html><head></head><body></body></html>\n").hexdigest(),
    hashlib.sha256(b"<!DOCTYPE html><html><head></head><body></body></html>").hexdigest(),
})

# Arms that are expected to invoke an LLM on every task (a 0-call or missing-call-telemetry result is invalid).
MODEL_DRIVEN_ARMS = frozenset({
    "browser_use",
    "playwright",
    "playwright_mcp",
    "stagehand",
    "compass_first_fallback",
})

# Sources that are legitimately zero-call (cached/saved deterministic replay).
ZERO_CALL_ALLOWED_SOURCES = frozenset({
    "exact_replay",
    "action_replay",
    "verified_native_success",
    "native_lookup",
    "approval_required",
    "cache_hit",
})

_EXTERNAL_BLOCK_RE = re.compile(
    r"\b(?:403|429|50[0234])\b|forbidden|access denied|cloudflare|captcha|bot check|just a moment|"
    r"verification page|(?:security|human|browser) (?:check|verification)|(?:site|server) (?:is|was) (?:down|unavailable)",
    re.I,
)

_INFRA_ERROR_RE = re.compile(
    r"authenticationerror|expired_secret_key|invalid_api_key|api key|browser.*(?:closed|crashed|failed|missing|launch)|"
    r"executable doesn'?t exist|playwright.*not installed|target page, context or browser has been closed|"
    r"invalid_run|connection refused|econnrefused|session_lost|server ended|brokenpipe|memoryerror|oserror|"
    r"permissionerror|winerror",
    re.I,
)


def nearest_rank_percentile(vals: Sequence[float], p: float) -> float:
    """Consistent nearest-rank percentile (matches preregistered scoreboard calculation)."""
    if not vals:
        return 0.0
    s = sorted(float(v) for v in vals)
    idx = min(len(s) - 1, max(0, math.ceil(p * len(s)) - 1))
    return s[idx]


def _parse_signed_int(val: Any) -> int | None:
    """Strictly parse a signed integer (rejecting bool, non-integer floats, and malformed strings)."""
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        if math.isfinite(val) and val.is_integer():
            return int(val)
        return None
    if isinstance(val, str):
        s = val.strip()
        if re.fullmatch(r"[+-]?\d+", s):
            return int(s)
        return None
    return None


def parse_nonneg_int(val: Any) -> int | None:
    """Strictly parse a non-negative integer without truncating floats or raising on malformed values."""
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, int):
        return val if val >= 0 else None
    if isinstance(val, float):
        if math.isfinite(val) and val >= 0.0 and val.is_integer():
            return int(val)
        return None
    if isinstance(val, str):
        s = val.strip()
        if re.fullmatch(r"\d+", s):
            return int(s)
        return None
    return None


def _finite_nonneg(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        x = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(x) or x < 0.0:
        return None
    return x


def row_task_key(row: Mapping[str, Any]) -> str | None:
    """Stable canonical task identity key across benchmark schemas. Returns None when identity fields are absent."""
    rep = row.get("replicate")
    tid = row.get("id") or row.get("task_id")
    if isinstance(tid, str) and tid.strip():
        return f"r{rep}:{tid.strip()}" if rep is not None else tid.strip()
    if tid is not None and not isinstance(tid, (dict, list, bool)):
        return f"r{rep}:{tid}" if rep is not None else str(tid)
    task = str(row.get("task") or "").strip()
    if not task:
        return None
    site_id = str(row.get("site_id") or row.get("domain") or "").strip()
    phase = str(row.get("phase") or row.get("role") or "").strip()
    base = f"{site_id}|{phase}|{task}"
    return f"r{rep}:{base}" if rep is not None else base


_row_task_key = row_task_key


def _row_calls_state(row: Mapping[str, Any], *, required_field: str | None = None) -> tuple[int | None, bool]:
    """Extract call count strictly. Returns ``(parsed_nonneg_int_or_None, malformed_or_conflicting)``.

    - Any malformed counter among ``model_calls``, ``calls``, ``turns`` returns ``(None, True)``.
    - Conflicting counters (e.g. ``model_calls=5`` and ``calls=0`` on the same row) return ``(None, True)``.
    - When ``required_field`` is specified, that field must be present (otherwise returns ``(None, False)``).
    """
    parsed_by_key: dict[str, int] = {}
    for key in ("model_calls", "calls", "turns"):
        if key in row and row[key] is not None:
            parsed = parse_nonneg_int(row[key])
            if parsed is None:
                return None, True
            parsed_by_key[key] = parsed
    if len(set(parsed_by_key.values())) > 1:
        return None, True
    if required_field is not None:
        if required_field not in parsed_by_key:
            return None, False
        return parsed_by_key[required_field], False
    for key in ("model_calls", "calls", "turns"):
        if key in parsed_by_key:
            return parsed_by_key[key], False
    return None, False


def _row_steps_state(row: Mapping[str, Any]) -> tuple[int | None, bool]:
    for key in ("steps", "steps_ok", "tool_calls"):
        if key in row and row[key] is not None:
            parsed = parse_nonneg_int(row[key])
            if parsed is None:
                return None, True
            return parsed, False
    return None, False


def _row_timing_status(row: Mapping[str, Any], *, required_field: str | None = None) -> str:
    """Return 'ok', 'missing', or 'invalid' for row duration telemetry.

    When ``required_field`` is specified (e.g. ``"s"`` for actions_v1/agent_v1, ``"elapsed_s"`` for blind_v1..v4),
    that exact field MUST be present and finite non-negative.
    """
    if required_field is not None:
        if required_field not in row or row[required_field] is None:
            return "missing"
        if _finite_nonneg(row[required_field]) is None:
            return "invalid"
    found_any = False
    for key in ("s", "elapsed_s", "wall_ms", "native_ms"):
        if key in row and row[key] is not None:
            found_any = True
            if _finite_nonneg(row[key]) is None:
                return "invalid"
    return "ok" if found_any else "missing"


def _row_cost_status(row: Mapping[str, Any], *, require_cost: bool = False) -> str:
    if "usd" not in row or row["usd"] is None:
        return "missing" if require_cost else "ok"
    return "ok" if _finite_nonneg(row["usd"]) is not None else "invalid"


def _row_landed_url(row: Mapping[str, Any]) -> str:
    for key in ("landed_url", "final_url", "url"):
        val = row.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip().lower()
    return ""


def _row_declared_arm(row: Mapping[str, Any]) -> str:
    for key in ("arm", "server"):
        val = row.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip().lower()
    return ""


def _row_reason_text(row: Mapping[str, Any]) -> str:
    parts = [
        str(row.get("error") or ""),
        str(row.get("reason") or ""),
        str(row.get("failure") or ""),
        str(row.get("invalid_reason") or ""),
    ]
    return " ".join(p for p in parts if p).strip()


def _is_answered_row(row: Mapping[str, Any]) -> bool:
    ans = row.get("answer")
    if ans is None:
        return False
    if isinstance(ans, str) and not ans.strip():
        return False
    return True


def is_external_block(row: Mapping[str, Any]) -> bool:
    """Whether a row was blocked by a down site, HTTP refusal, or human/bot check (matches actions_v1/compare.external)."""
    if row.get("failure_class") == "external" or "human check" in str(row.get("reason") or ""):
        return True
    grade = str(row.get("grade") or "").strip().lower()
    if grade == "blocked_external":
        return True
    return grade == "unsure" and bool(_EXTERNAL_BLOCK_RE.search(f"{row.get('reason') or ''} {row.get('answer') or ''}"))


def _is_external_or_oracle_excluded(row: Mapping[str, Any]) -> bool:
    grade = str(row.get("grade") or "").strip().lower()
    if grade in ("blocked_external", "oracle_error"):
        return True
    if row.get("failure_class") == "external" or row.get("failure") == "external":
        return True
    reason = _row_reason_text(row)
    if "human check" in reason.lower():
        return True
    if grade == "unsure" and _EXTERNAL_BLOCK_RE.search(f"{reason} {row.get('answer') or ''}"):
        return True
    if not grade and str(row.get("status") or "").strip().lower() == "unsure" and _EXTERNAL_BLOCK_RE.search(
        f"{reason} {row.get('answer') or ''}"
    ):
        return True
    return False


def is_excluded_pair_row(row: Mapping[str, Any], *, arm_name: str = "") -> bool:
    """Single canonical eligibility exclusion predicate shared across validation, report generation, and reconciliation."""
    outcome = classify_row_outcome(row, arm_name=arm_name)
    return outcome in ("external_block", "oracle_error") or _is_external_or_oracle_excluded(row)


def classify_row_outcome(row: Mapping[str, Any], *, arm_name: str = "") -> str:
    """Separate infrastructure failures from external site blocks, oracle errors, wrong answers, and genuine abstentions."""
    arm = (arm_name or _row_declared_arm(row)).strip().lower()
    status = str(row.get("status") or "").strip().lower()
    grade = str(row.get("grade") or "").strip().lower()
    source = str(row.get("source") or "").strip().lower()
    reason = _row_reason_text(row)
    landed = _row_landed_url(row)
    calls, _ = _row_calls_state(row)
    steps, _ = _row_steps_state(row)
    correct = bool(row.get("correct")) or grade == "correct"
    wrong = bool(row.get("wrong")) or grade == "wrong"

    if grade == "oracle_error":
        return "oracle_error"
    if correct:
        return "correct"
    if status == "invalid_run" or source == "invalid_run":
        return "infrastructure_failure"
    if status == "approval_required" or source == "approval_required":
        return "approval_stop"
    if grade == "blocked_external" or row.get("failure_class") == "external" or row.get("failure") == "external":
        return "external_block"
    if _INFRA_ERROR_RE.search(reason):
        return "infrastructure_failure"
    if status == "error" and not _EXTERNAL_BLOCK_RE.search(reason):
        return "infrastructure_failure"
    if landed == "about:blank" and (steps in (None, 0)) and (calls in (None, 0)):
        return "infrastructure_failure"
    if arm in MODEL_DRIVEN_ARMS and (calls in (None, 0)) and not _is_answered_row(row):
        return "infrastructure_failure"
    if row.get("used_fallback") and (calls in (None, 0)) and not _is_answered_row(row):
        return "infrastructure_failure"
    if _EXTERNAL_BLOCK_RE.search(reason) and not _is_answered_row(row):
        return "external_block"
    if wrong:
        return "wrong_answer"
    return "genuine_abstention"


_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")

_VALID_GRADES = frozenset({"correct", "wrong", "unsure", "oracle_error", "blocked_external"})

_VALID_STATUSES = frozenset({
    "verified",
    "completed",
    "fallback",
    "unsure",
    "answer",
    "abstained",
    "error",
    "timeout",
    "blocked",
    "approval_required",
    "invalid_run",
})


def _norm_expected(val: Any) -> str:
    """Match ``benchmarks/actions_v1/run.py::_norm`` strictly so unusable expected values fail closed."""
    if not isinstance(val, str):
        return ""
    s = unicodedata.normalize("NFKC", val).casefold()
    s = re.sub(r"[\u2018\u2019`]", "'", s)
    s = re.sub(r"[\u201c\u201d]", '"', s)
    return re.sub(r"\s+", " ", s).strip(" .\"'")


def _check_sha256_digest(label: str, want_sha: Any, actual_path: Path) -> str | None:
    if not actual_path.is_file():
        return f"listed evidence artifact missing: {label}"
    if not isinstance(want_sha, str) or not _SHA256_HEX_RE.fullmatch(want_sha.strip().lower()):
        return f"{label}: missing or malformed sha256 digest in evidence_hashes ({want_sha!r})"
    want_norm = want_sha.strip().lower()
    actual_sha = hashlib.sha256(actual_path.read_bytes()).hexdigest()
    if actual_sha != want_norm:
        return (
            f"{label}: sha256 mismatch against reproducibility evidence_hashes "
            f"(expected {want_norm[:12]}, got {actual_sha[:12]})"
        )
    return None


def _resolve_evidence_path(dir_path: Path, fname: str, *, rows_path: Path | None = None) -> Path | None:
    """Resolve a listed evidence file relative to ``dir_path``.

    Legacy subdirectory fallback (``traces/`` and ``logs/``) is restricted strictly to unqualified
    filenames (``len(rel.parts) == 1``); explicit relative paths like ``traces/run_001.json`` must exist
    at that exact path under ``dir_path``.
    """
    rel = Path(fname)
    if rel.is_absolute() or ".." in rel.parts:
        return None
    if rows_path is not None and fname == rows_path.name:
        return rows_path
    direct = dir_path / rel
    if direct.is_file() or len(rel.parts) > 1:
        return direct
    for subdir in ("traces", "logs"):
        cand = dir_path / subdir / rel
        if cand.is_file():
            return cand
    return direct


def verify_directory_artifact_integrity(
    dir_path: Path,
    *,
    rows_path: Path,
    actual_row_count: int,
    meta: Mapping[str, Any],
) -> list[str]:
    """Detect symmetric truncation or tampering by checking rows.jsonl and evidence files against metadata.json."""
    errors: list[str] = []
    label = dir_path.name
    comp = meta.get("completed_rows")
    if comp is not None:
        comp_int = parse_nonneg_int(comp)
        if comp_int is None or comp_int != actual_row_count:
            errors.append(f"{label}: actual row count {actual_row_count} != metadata completed_rows {comp!r}")
    exp = meta.get("expected_task_count")
    if exp is not None:
        exp_int = parse_nonneg_int(exp)
        if exp_int is None or actual_row_count < exp_int:
            errors.append(f"{label}: actual row count {actual_row_count} < metadata expected_task_count {exp!r}")
    ev = meta.get("evidence_hashes")
    if isinstance(ev, Mapping):
        ev_files = ev.get("files")
        if isinstance(ev_files, Mapping):
            for fname, want_sha in ev_files.items():
                fp = _resolve_evidence_path(dir_path, str(fname), rows_path=rows_path)
                if fp is None:
                    errors.append(f"{label}/{fname}: unsafe evidence path")
                    continue
                err = _check_sha256_digest(f"{label}/{fname}", want_sha, fp)
                if err:
                    errors.append(err)
    return errors


def _audit_arm_rows(
    rows: Sequence[Mapping[str, Any]],
    *,
    arm_name: str,
    expect_model_calls: bool,
    require_call_telemetry: bool = False,
    required_calls_field: str | None = None,
    require_status: bool = False,
    require_cost: bool = False,
    required_timing_field: str | None = None,
    require_grade: bool = False,
    require_answer_field: bool = False,
    require_expected_field: bool = False,
    require_evidence_on_answered: bool = False,
    allow_evidence_free_abstentions: bool = False,
) -> dict[str, Any]:
    """Audit one arm's raw rows for identity, arm label, telemetry, call counts, answers, blank pages, evidence, and infra."""
    n = len(rows)
    want_arm = arm_name.strip().lower()
    missing_task_id_rows: list[int] = []
    missing_telemetry_rows: list[str] = []
    invalid_telemetry_rows: list[str] = []
    missing_call_telemetry_rows: list[str] = []
    contradictory_answer_rows: list[str] = []
    wrong_arm_rows: list[str] = []
    zero_call_rows: list[str] = []
    blank_page_rows: list[str] = []
    empty_evidence_rows: list[str] = []
    empty_evidence_answered_rows: list[str] = []
    evidence_free_abstention_rows: list[str] = []
    invalid_run_rows: list[str] = []
    infra_failure_rows: list[str] = []
    external_block_rows: list[str] = []
    oracle_error_rows: list[str] = []
    genuine_abstention_rows: list[str] = []
    evidence_hashes: list[tuple[str, str]] = []
    seen_keys: dict[str, int] = {}
    excluded_keys: set[str] = set()

    total_calls = 0
    calls_present = 0
    declared_arms_seen: set[str] = set()

    for idx, row in enumerate(rows):
        key = _row_task_key(row)
        if key is None:
            missing_task_id_rows.append(idx)
            key_label = f"<missing_id@{idx}>"
        else:
            seen_keys[key] = seen_keys.get(key, 0) + 1
            key_label = key

        declared = _row_declared_arm(row)
        if declared:
            declared_arms_seen.add(declared)
            if want_arm and declared != want_arm:
                wrong_arm_rows.append(f"{key_label}(declared={declared})")

        calls, calls_malformed = _row_calls_state(row, required_field=required_calls_field)
        steps, steps_malformed = _row_steps_state(row)
        landed = _row_landed_url(row)
        start_url = str(row.get("start_url") or "").strip().lower()
        source = str(row.get("source") or "").strip().lower()
        raw_status = row.get("status")
        has_raw_status = raw_status is not None and raw_status != ""
        has_canonical_status = isinstance(raw_status, str) and raw_status in _VALID_STATUSES
        status = raw_status if has_canonical_status else ""
        raw_grade = row.get("grade")
        has_raw_grade = raw_grade is not None and raw_grade != ""
        has_canonical_grade = isinstance(raw_grade, str) and raw_grade in _VALID_GRADES
        grade = raw_grade if has_canonical_grade else ""
        ev_sha = str(row.get("evidence_sha256") or "").strip().lower()

        raw_expected = row.get("expected")
        has_raw_expected = "expected" in row and raw_expected is not None
        has_usable_expected = has_raw_expected and bool(_norm_expected(raw_expected))

        timing_state = _row_timing_status(row, required_field=required_timing_field)
        cost_state = _row_cost_status(row, require_cost=require_cost)
        has_status = bool(status)
        has_status_or_grade = has_status or has_canonical_grade or ("correct" in row and isinstance(row.get("correct"), bool))
        if (
            (require_status and not has_raw_status)
            or (require_grade and not has_raw_grade)
            or (require_answer_field and "answer" not in row)
            or (require_expected_field and not has_raw_expected)
            or (not has_status_or_grade)
            or timing_state == "missing"
            or cost_state == "missing"
        ):
            missing_telemetry_rows.append(key_label)
        if (
            (has_raw_status and not has_canonical_status)
            or (has_raw_grade and not has_canonical_grade)
            or (require_expected_field and has_raw_expected and not has_usable_expected)
            or timing_state == "invalid"
            or cost_state == "invalid"
            or calls_malformed
            or steps_malformed
        ):
            invalid_telemetry_rows.append(key_label)

        # Contradictory answer state: claiming answer/verified/correct while answer is empty/None.
        has_answer_field = any(k in row for k in ("answer", "raw", "value"))
        claims_answer = bool(row.get("correct")) or grade == "correct" or status in ("answer", "verified")
        answered = _is_answered_row(row)
        if claims_answer and not answered and (has_answer_field or require_evidence_on_answered):
            contradictory_answer_rows.append(key_label)

        outcome = classify_row_outcome(row, arm_name=arm_name)
        if is_excluded_pair_row(row, arm_name=arm_name):
            if key is not None:
                excluded_keys.add(key)

        need_calls = expect_model_calls or require_call_telemetry
        if calls is not None:
            calls_present += 1
            total_calls += calls
        elif need_calls and not calls_malformed:
            if not (outcome == "infrastructure_failure" and _row_reason_text(row)):
                missing_call_telemetry_rows.append(key_label)

        if status == "invalid_run" or source == "invalid_run":
            invalid_run_rows.append(key_label)

        is_reused_zero_call = bool(row.get("reused") or row.get("reused_method")) or source in ZERO_CALL_ALLOWED_SOURCES
        if expect_model_calls and calls == 0:
            zero_call_rows.append(key_label)
        elif not expect_model_calls and row.get("used_fallback") and calls in (None, 0) and not is_reused_zero_call:
            zero_call_rows.append(key_label)

        if landed == "about:blank" and (start_url.startswith(("http://", "https://")) or steps == 0 or not answered):
            blank_page_rows.append(key_label)

        if require_evidence_on_answered and (answered or claims_answer) and (not ev_sha or ev_sha in BLANK_HTML_SHA256S):
            empty_evidence_answered_rows.append(key_label)
            empty_evidence_rows.append(key_label)
        elif ev_sha:
            if ev_sha in BLANK_HTML_SHA256S:
                is_clean_early_abstain = (
                    allow_evidence_free_abstentions
                    and ev_sha == EMPTY_BYTES_SHA256
                    and not answered
                    and not claims_answer
                    and landed != "about:blank"
                    and outcome == "genuine_abstention"
                )
                if is_clean_early_abstain:
                    evidence_free_abstention_rows.append(key_label)
                else:
                    empty_evidence_rows.append(key_label)
                    if answered or claims_answer:
                        empty_evidence_answered_rows.append(key_label)
            evidence_hashes.append((str(row.get("domain") or row.get("site_id") or key_label), ev_sha))

        if outcome == "infrastructure_failure":
            infra_failure_rows.append(key_label)
        elif outcome == "external_block":
            external_block_rows.append(key_label)
        elif outcome == "oracle_error":
            oracle_error_rows.append(key_label)
        elif outcome == "genuine_abstention":
            genuine_abstention_rows.append(key_label)

    duplicate_keys = sorted(k for k, count in seen_keys.items() if count > 1)

    identical_evidence_across_sites = False
    if len(evidence_hashes) >= 3:
        unique_hashes = {h for _, h in evidence_hashes}
        unique_sites = {s for s, _ in evidence_hashes}
        if len(unique_hashes) == 1 and len(unique_sites) >= 2:
            identical_evidence_across_sites = True

    all_zero_calls = expect_model_calls and n > 0 and calls_present == n and total_calls == 0

    return {
        "arm": arm_name,
        "count": n,
        "declared_arms_seen": sorted(declared_arms_seen),
        "wrong_arm_rows": wrong_arm_rows,
        "missing_task_id_rows": missing_task_id_rows,
        "missing_telemetry_rows": missing_telemetry_rows,
        "invalid_telemetry_rows": invalid_telemetry_rows,
        "missing_call_telemetry_rows": missing_call_telemetry_rows,
        "contradictory_answer_rows": contradictory_answer_rows,
        "expect_model_calls": expect_model_calls,
        "total_model_calls": total_calls,
        "all_zero_calls": all_zero_calls,
        "zero_call_rows": zero_call_rows,
        "blank_page_rows": blank_page_rows,
        "empty_evidence_rows": empty_evidence_rows,
        "empty_evidence_answered_rows": empty_evidence_answered_rows,
        "evidence_free_abstention_rows": evidence_free_abstention_rows,
        "identical_evidence_across_sites": identical_evidence_across_sites,
        "invalid_run_rows": invalid_run_rows,
        "duplicate_task_keys": duplicate_keys,
        "infrastructure_failures": len(infra_failure_rows),
        "infrastructure_failure_rows": infra_failure_rows,
        "external_blocks": len(external_block_rows),
        "oracle_errors": len(oracle_error_rows),
        "genuine_abstentions": len(genuine_abstention_rows),
        "task_keys": sorted(seen_keys),
        "excluded_keys": sorted(excluded_keys),
    }


def _audit_reproducibility_list(
    repro_items: Sequence[Mapping[str, Any]],
    *,
    metadata_errors: Sequence[str] = (),
    expected_metadata_count: int | None = None,
) -> tuple[list[str], list[str]]:
    """Validate reproducibility metadata consistently across all participating runs.

    Returns ``(validity_reasons, publishability_reasons)``.
    - Legacy runs with zero metadata files remain valid if execution checks pass, but are NEVER publishable.
    - Partial metadata (some participating runs have metadata.json while others omit it) fails validity.
    - Any metadata file that omits ``workload_hash`` or ``grader_version`` (null/empty) fails validity & publishability.
    """
    val_reasons: list[str] = []
    pub_reasons: list[str] = []

    for err in metadata_errors:
        val_reasons.append(f"unreadable metadata: {err}")

    if not repro_items:
        pub_reasons.append("missing reproducibility metadata")
        return val_reasons, pub_reasons

    if expected_metadata_count is not None and len(repro_items) < expected_metadata_count:
        val_reasons.append(
            f"incomplete reproducibility metadata: only {len(repro_items)} of {expected_metadata_count} "
            f"participating run(s) provided metadata.json"
        )

    workload_hashes: set[str] = set()
    grader_versions: set[str] = set()
    with_wh = 0
    with_gv = 0
    for idx, m in enumerate(repro_items):
        label = str(m.get("label") or m.get("benchmark") or f"run[{idx}]")
        wh = str(m.get("workload_hash") or "").strip()
        gv = str(m.get("grader_version") or "").strip()
        if wh:
            with_wh += 1
            workload_hashes.add(wh)
        else:
            pub_reasons.append(f"missing workload_hash in reproducibility metadata ({label})")
            if "workload_hash" in m:
                val_reasons.append(f"missing workload_hash in reproducibility metadata ({label})")
        if gv:
            with_gv += 1
            grader_versions.add(gv)
        else:
            pub_reasons.append(f"missing grader_version in reproducibility metadata ({label})")
            if "grader_version" in m:
                val_reasons.append(f"missing grader_version in reproducibility metadata ({label})")
        if m.get("working_tree_dirty"):
            pub_reasons.append(f"working tree was dirty during benchmark run ({label})")
        if not m.get("git_commit") or m.get("git_commit") == "unknown":
            pub_reasons.append(f"missing git_commit in reproducibility metadata ({label})")
        if not m.get("working_tree_fingerprint"):
            pub_reasons.append(f"missing working_tree_fingerprint in reproducibility metadata ({label})")

    if 0 < with_wh < len(repro_items):
        val_reasons.append(
            f"missing workload_hash in {len(repro_items) - with_wh} of {len(repro_items)} participating run(s)"
        )
    if 0 < with_gv < len(repro_items):
        val_reasons.append(
            f"missing grader_version in {len(repro_items) - with_gv} of {len(repro_items)} participating run(s)"
        )
    if len(workload_hashes) > 1:
        val_reasons.append(f"workload_hash mismatch across participating runs ({len(workload_hashes)} distinct hashes)")
    if len(grader_versions) > 1:
        val_reasons.append(f"grader_version mismatch across participating runs ({len(grader_versions)} distinct hashes)")

    return val_reasons, pub_reasons


def validate_paired_rows(
    treatment_rows: Sequence[Mapping[str, Any]],
    baseline_rows: Sequence[Mapping[str, Any]],
    *,
    treatment_arm: str = "compass",
    baseline_arm: str = "browser_use",
    expected_task_keys: Sequence[str] | None = None,
    baseline_expect_model_calls: bool | None = None,
    treatment_expect_model_calls: bool = False,
    require_treatment_call_telemetry: bool = True,
    required_calls_field: str | None = None,
    require_status: bool = False,
    require_cost: bool = False,
    required_timing_field: str | None = None,
    require_grade: bool = False,
    require_answer_field: bool = False,
    require_expected_field: bool = False,
    require_evidence_on_answered: bool = False,
    aborted_error: str | None = None,
    reproducibility: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None = None,
    expected_metadata_count: int | None = None,
    metadata_errors: Sequence[str] = (),
    truncation_errors: Sequence[str] = (),
    max_infra_failure_rate: float = 0.25,
    allowed_one_sided_cap_stop: tuple[str, int] | None = None,
) -> dict[str, Any]:
    """Validate a paired benchmark comparison and return separate ``completed``, ``valid``, ``publishable`` flags."""
    if baseline_expect_model_calls is None:
        baseline_expect_model_calls = baseline_arm.strip().lower() in MODEL_DRIVEN_ARMS

    t_audit = _audit_arm_rows(
        treatment_rows,
        arm_name=treatment_arm,
        expect_model_calls=treatment_expect_model_calls,
        require_call_telemetry=require_treatment_call_telemetry,
        required_calls_field=required_calls_field,
        require_status=require_status,
        require_cost=require_cost,
        required_timing_field=required_timing_field,
        require_grade=require_grade,
        require_answer_field=require_answer_field,
        require_expected_field=require_expected_field,
        require_evidence_on_answered=require_evidence_on_answered,
    )
    b_audit = _audit_arm_rows(
        baseline_rows,
        arm_name=baseline_arm,
        expect_model_calls=baseline_expect_model_calls,
        require_call_telemetry=baseline_expect_model_calls,
        required_calls_field=required_calls_field,
        require_status=require_status,
        require_cost=require_cost,
        required_timing_field=required_timing_field,
        require_grade=require_grade,
        require_answer_field=require_answer_field,
        require_expected_field=require_expected_field,
        require_evidence_on_answered=require_evidence_on_answered,
    )

    t_keys = set(t_audit["task_keys"])
    b_keys = set(b_audit["task_keys"])
    matched_keys = sorted(t_keys & b_keys)
    excluded_union = set(t_audit["excluded_keys"]) | set(b_audit["excluded_keys"])
    eligible_keys = [k for k in matched_keys if k not in excluded_union]

    only_in_treatment = sorted(t_keys - b_keys)
    only_in_baseline = sorted(b_keys - t_keys)

    expected_set = set(expected_task_keys) if expected_task_keys else None
    missing_expected_treatment = sorted(expected_set - t_keys) if expected_set is not None else []
    missing_expected_baseline = sorted(expected_set - b_keys) if expected_set is not None else []

    completion_reasons: list[str] = []
    validity_reasons: list[str] = []
    publishability_reasons: list[str] = []

    if aborted_error:
        completion_reasons.append(f"run aborted: {aborted_error}")
    for err in truncation_errors:
        completion_reasons.append(f"truncation/artifact mismatch: {err}")
        validity_reasons.append(f"truncation/artifact mismatch: {err}")
    if not treatment_rows or not baseline_rows:
        completion_reasons.append(
            f"missing arm records ({treatment_arm}={len(treatment_rows)}, {baseline_arm}={len(baseline_rows)})"
        )
    if t_audit["missing_task_id_rows"] or b_audit["missing_task_id_rows"]:
        completion_reasons.append(
            f"missing task identifiers ({treatment_arm}={len(t_audit['missing_task_id_rows'])}, "
            f"{baseline_arm}={len(b_audit['missing_task_id_rows'])})"
        )
    if only_in_treatment:
        completion_reasons.append(f"{len(only_in_treatment)} task(s) present only in {treatment_arm}")
    if only_in_baseline:
        completion_reasons.append(f"{len(only_in_baseline)} task(s) present only in {baseline_arm}")
    if missing_expected_treatment:
        completion_reasons.append(f"{len(missing_expected_treatment)} expected task(s) missing in {treatment_arm}")
    if missing_expected_baseline:
        completion_reasons.append(f"{len(missing_expected_baseline)} expected task(s) missing in {baseline_arm}")
    if t_audit["duplicate_task_keys"]:
        completion_reasons.append(f"duplicate task keys in {treatment_arm}: {len(t_audit['duplicate_task_keys'])}")
    if b_audit["duplicate_task_keys"]:
        completion_reasons.append(f"duplicate task keys in {baseline_arm}: {len(b_audit['duplicate_task_keys'])}")

    completed = len(completion_reasons) == 0 and len(matched_keys) > 0

    # Validity checks: fail closed on missing/invalid telemetry, arm spoofing, contradictory answers, zero-call baselines, and empty cohorts.
    if treatment_arm.strip().lower() == baseline_arm.strip().lower():
        validity_reasons.append(f"treatment and baseline arms are identical ({treatment_arm!r})")
    if t_audit["wrong_arm_rows"]:
        validity_reasons.append(
            f"{treatment_arm!r} input contains {len(t_audit['wrong_arm_rows'])} row(s) declared as another arm "
            f"({t_audit['declared_arms_seen']})"
        )
    if b_audit["wrong_arm_rows"]:
        validity_reasons.append(
            f"{baseline_arm!r} input contains {len(b_audit['wrong_arm_rows'])} row(s) declared as another arm "
            f"({b_audit['declared_arms_seen']})"
        )
    if t_audit["missing_task_id_rows"] or b_audit["missing_task_id_rows"]:
        validity_reasons.append(
            f"rows missing task identity ({treatment_arm}={len(t_audit['missing_task_id_rows'])}, "
            f"{baseline_arm}={len(b_audit['missing_task_id_rows'])})"
        )
    if t_audit["missing_telemetry_rows"] or b_audit["missing_telemetry_rows"]:
        validity_reasons.append(
            f"rows missing required status/timing/cost telemetry ({treatment_arm}={len(t_audit['missing_telemetry_rows'])}, "
            f"{baseline_arm}={len(b_audit['missing_telemetry_rows'])})"
        )
    if t_audit["invalid_telemetry_rows"] or b_audit["invalid_telemetry_rows"]:
        validity_reasons.append(
            f"rows with invalid negative/non-finite/malformed telemetry ({treatment_arm}={len(t_audit['invalid_telemetry_rows'])}, "
            f"{baseline_arm}={len(b_audit['invalid_telemetry_rows'])})"
        )
    if t_audit["contradictory_answer_rows"] or b_audit["contradictory_answer_rows"]:
        validity_reasons.append(
            f"contradictory answer states claiming success/answer with empty answer "
            f"({treatment_arm}={len(t_audit['contradictory_answer_rows'])}, "
            f"{baseline_arm}={len(b_audit['contradictory_answer_rows'])})"
        )
    if b_audit["missing_call_telemetry_rows"]:
        validity_reasons.append(
            f"model-driven baseline {baseline_arm!r} missing call telemetry on "
            f"{len(b_audit['missing_call_telemetry_rows'])} row(s)"
        )
    if t_audit["missing_call_telemetry_rows"]:
        validity_reasons.append(
            f"{treatment_arm!r} missing call telemetry on {len(t_audit['missing_call_telemetry_rows'])} row(s)"
        )
    if len(matched_keys) == 0:
        validity_reasons.append("zero matched task identities between arms")
    elif len(eligible_keys) == 0:
        validity_reasons.append(
            f"zero eligible/gradable pairs after excluding {len(matched_keys)} external-block/oracle-error pair(s)"
        )

    if only_in_treatment or only_in_baseline:
        cap_ok = False
        if allowed_one_sided_cap_stop is not None:
            cap_side, max_extra = allowed_one_sided_cap_stop
            if cap_side == treatment_arm and not only_in_baseline and len(only_in_treatment) <= max_extra:
                cap_ok = True
            elif cap_side == baseline_arm and not only_in_treatment and len(only_in_baseline) <= max_extra:
                cap_ok = True
        if not cap_ok:
            validity_reasons.append(
                f"mismatched task identities between arms (only_{treatment_arm}={len(only_in_treatment)}, "
                f"only_{baseline_arm}={len(only_in_baseline)})"
            )

    if t_audit["duplicate_task_keys"] or b_audit["duplicate_task_keys"]:
        validity_reasons.append("duplicate task identities detected within an arm")
    if missing_expected_treatment or missing_expected_baseline:
        validity_reasons.append(
            f"missing expected task identities ({treatment_arm}={len(missing_expected_treatment)}, "
            f"{baseline_arm}={len(missing_expected_baseline)})"
        )
    if b_audit["all_zero_calls"]:
        validity_reasons.append(
            f"model-driven baseline {baseline_arm!r} recorded 0 model calls across all {b_audit['count']} rows"
        )
    elif b_audit["zero_call_rows"]:
        validity_reasons.append(
            f"model-driven baseline {baseline_arm!r} had {len(b_audit['zero_call_rows'])} row(s) with 0 model calls"
        )
    if t_audit["all_zero_calls"]:
        validity_reasons.append(
            f"model-driven arm {treatment_arm!r} recorded 0 model calls across all {t_audit['count']} rows"
        )
    elif t_audit["zero_call_rows"]:
        validity_reasons.append(
            f"{treatment_arm!r} recorded 0 model calls on {len(t_audit['zero_call_rows'])} row(s)"
        )
    if b_audit["blank_page_rows"]:
        validity_reasons.append(
            f"{baseline_arm!r} landed on about:blank on {len(b_audit['blank_page_rows'])} row(s)"
        )
    if t_audit["blank_page_rows"]:
        validity_reasons.append(
            f"{treatment_arm!r} landed on about:blank on {len(t_audit['blank_page_rows'])} row(s)"
        )
    if b_audit["empty_evidence_rows"] or t_audit["empty_evidence_rows"]:
        validity_reasons.append(
            f"empty/blank evidence detected ({treatment_arm}={len(t_audit['empty_evidence_rows'])}, "
            f"{baseline_arm}={len(b_audit['empty_evidence_rows'])})"
        )
    if b_audit["identical_evidence_across_sites"]:
        validity_reasons.append(
            f"{baseline_arm!r} recorded identical evidence_sha256 across all distinct sites"
        )
    if t_audit["identical_evidence_across_sites"]:
        validity_reasons.append(
            f"{treatment_arm!r} recorded identical evidence_sha256 across all distinct sites"
        )
    if b_audit["invalid_run_rows"] or t_audit["invalid_run_rows"]:
        validity_reasons.append(
            f"invalid_run rows present ({treatment_arm}={len(t_audit['invalid_run_rows'])}, "
            f"{baseline_arm}={len(b_audit['invalid_run_rows'])})"
        )

    for audit in (t_audit, b_audit):
        if audit["count"] > 0:
            infra_rate = audit["infrastructure_failures"] / audit["count"]
            if infra_rate > max_infra_failure_rate:
                validity_reasons.append(
                    f"{audit['arm']!r} infrastructure failure rate {infra_rate:.1%} exceeds {max_infra_failure_rate:.0%} "
                    f"({audit['infrastructure_failures']}/{audit['count']})"
                )

    repro_list: list[Mapping[str, Any]] = []
    if isinstance(reproducibility, Mapping):
        repro_list = [reproducibility]
    elif isinstance(reproducibility, Sequence):
        repro_list = [m for m in reproducibility if isinstance(m, Mapping)]

    repro_val, repro_pub = _audit_reproducibility_list(
        repro_list,
        metadata_errors=metadata_errors,
        expected_metadata_count=expected_metadata_count,
    )
    validity_reasons.extend(repro_val)

    valid = len(validity_reasons) == 0

    if not completed:
        publishability_reasons.extend(completion_reasons)
    if not valid:
        publishability_reasons.extend(validity_reasons)
    if t_audit["infrastructure_failures"] > 0 or b_audit["infrastructure_failures"] > 0:
        publishability_reasons.append(
            f"unresolved infrastructure failures ({treatment_arm}={t_audit['infrastructure_failures']}, "
            f"{baseline_arm}={b_audit['infrastructure_failures']})"
        )
    publishability_reasons.extend(repro_pub)

    dedup_pub = list(dict.fromkeys(publishability_reasons))
    publishable = completed and valid and len(dedup_pub) == 0

    return {
        "completed": completed,
        "valid": valid,
        "publishable": publishable,
        "matched_pairs": len(matched_keys),
        "eligible_pairs": len(eligible_keys),
        "excluded_pairs": len(matched_keys) - len(eligible_keys),
        "completion_reasons": completion_reasons,
        "validity_reasons": validity_reasons,
        "publishability_reasons": dedup_pub,
        "task_identity_check": {
            "matched": len(matched_keys),
            "eligible": len(eligible_keys),
            f"only_in_{treatment_arm}": only_in_treatment,
            f"only_in_{baseline_arm}": only_in_baseline,
            f"missing_expected_{treatment_arm}": missing_expected_treatment,
            f"missing_expected_{baseline_arm}": missing_expected_baseline,
        },
        "arms": {
            treatment_arm: {k: v for k, v in t_audit.items() if k not in ("task_keys", "excluded_keys")},
            baseline_arm: {k: v for k, v in b_audit.items() if k not in ("task_keys", "excluded_keys")},
        },
    }


def validate_compass_first_report(
    report: Mapping[str, Any],
    *,
    max_infra_failure_rate: float = 0.25,
) -> dict[str, Any]:
    """Validate a ``compass_first_paired_live_v1`` or ``compass_first_native_only_dev_v1`` JSON report."""
    records = list(report.get("records") or [])
    native_only = bool(report.get("native_only_mode"))
    aborted = report.get("aborted_error")
    repro = report.get("reproducibility")

    cf_rows = [r for r in records if str(r.get("arm") or "") == "compass_first"]
    bu_rows = [r for r in records if str(r.get("arm") or "") == "browser_use"]

    if native_only:
        cf_audit = _audit_arm_rows(
            cf_rows,
            arm_name="compass_first",
            expect_model_calls=False,
            require_call_telemetry=False,
            require_status=True,
            require_evidence_on_answered=True,
            allow_evidence_free_abstentions=True,
        )
        comp_reasons: list[str] = []
        val_reasons: list[str] = []
        if aborted:
            comp_reasons.append(f"run aborted: {aborted}")
        if not cf_rows:
            comp_reasons.append("no compass_first records")
        if cf_audit["missing_task_id_rows"]:
            comp_reasons.append(f"rows missing task identity: {len(cf_audit['missing_task_id_rows'])}")
            val_reasons.append(f"rows missing task identity: {len(cf_audit['missing_task_id_rows'])}")
        if cf_audit["missing_telemetry_rows"]:
            val_reasons.append(
                f"rows missing required status/timing telemetry: {len(cf_audit['missing_telemetry_rows'])}"
            )
        if cf_audit["invalid_telemetry_rows"]:
            val_reasons.append(
                f"rows with invalid negative/non-finite/malformed telemetry: {len(cf_audit['invalid_telemetry_rows'])}"
            )
        if cf_audit["contradictory_answer_rows"]:
            val_reasons.append(
                f"contradictory answer states claiming answer/correct with empty answer: "
                f"{len(cf_audit['contradictory_answer_rows'])}"
            )
        if cf_audit["duplicate_task_keys"]:
            comp_reasons.append(f"duplicate task keys: {len(cf_audit['duplicate_task_keys'])}")
            val_reasons.append(f"duplicate task keys: {len(cf_audit['duplicate_task_keys'])}")
        if cf_audit["blank_page_rows"]:
            val_reasons.append(f"compass_first landed on about:blank on {len(cf_audit['blank_page_rows'])} row(s)")
        if cf_audit["empty_evidence_rows"]:
            val_reasons.append(
                f"empty/blank/missing evidence on {len(cf_audit['empty_evidence_rows'])} non-abstention row(s)"
            )
        if cf_audit["empty_evidence_answered_rows"]:
            val_reasons.append(
                f"answered row(s) with missing or blank evidence: {len(cf_audit['empty_evidence_answered_rows'])}"
            )
        if cf_rows and len(cf_audit["evidence_free_abstention_rows"]) + len(cf_audit["empty_evidence_rows"]) == len(cf_rows):
            val_reasons.append("all native-only rows recorded empty evidence")
        if cf_audit["identical_evidence_across_sites"]:
            val_reasons.append("compass_first recorded identical evidence_sha256 across distinct sites")
        if cf_audit["invalid_run_rows"]:
            val_reasons.append(f"invalid_run rows present: {len(cf_audit['invalid_run_rows'])}")
        if cf_rows and (cf_audit["infrastructure_failures"] / len(cf_rows)) > max_infra_failure_rate:
            val_reasons.append(
                f"compass_first infrastructure failure rate {cf_audit['infrastructure_failures']}/{len(cf_rows)} "
                f"exceeds {max_infra_failure_rate:.0%}"
            )
        repro_list = [repro] if isinstance(repro, Mapping) else []
        r_val, r_pub = _audit_reproducibility_list(repro_list)
        val_reasons.extend(r_val)
        completed = bool(report.get("completed", True)) and not comp_reasons
        valid = not val_reasons and bool(cf_rows)
        pub_reasons = list(dict.fromkeys([*comp_reasons, *val_reasons, *r_pub]))
        if cf_audit["infrastructure_failures"] > 0:
            pub_reasons.append(f"unresolved infrastructure failures ({cf_audit['infrastructure_failures']})")
        pub_reasons = list(dict.fromkeys(pub_reasons))
        return {
            "completed": completed,
            "valid": valid,
            "publishable": completed and valid and not pub_reasons,
            "native_only_mode": True,
            "evidence_free_abstentions": len(cf_audit["evidence_free_abstention_rows"]),
            "completion_reasons": comp_reasons,
            "validity_reasons": val_reasons,
            "publishability_reasons": pub_reasons,
            "arms": {"compass_first": {k: v for k, v in cf_audit.items() if k not in ("task_keys", "excluded_keys")}},
        }

    result = validate_paired_rows(
        cf_rows,
        bu_rows,
        treatment_arm="compass_first",
        baseline_arm="browser_use",
        baseline_expect_model_calls=True,
        treatment_expect_model_calls=False,
        require_treatment_call_telemetry=True,
        require_status=True,
        require_evidence_on_answered=True,
        aborted_error=aborted,
        reproducibility=repro,
        max_infra_failure_rate=max_infra_failure_rate,
    )
    if report.get("completed") is False and result["completed"]:
        result["completed"] = False
        result["completion_reasons"].append("report.completed is False")
        result["publishable"] = False
        result["publishability_reasons"].append("report.completed is False")
    return result


def _verify_listed_evidence_files(base_dir: Path, repro: Mapping[str, Any] | None) -> list[str]:
    """Verify EVERY file listed in ``repro['evidence_hashes']['files']`` exists and has a valid matching SHA-256."""
    errors: list[str] = []
    if not isinstance(repro, Mapping) or not isinstance(repro.get("evidence_hashes"), Mapping):
        return errors
    ev_files = repro["evidence_hashes"].get("files")
    if not isinstance(ev_files, Mapping):
        return errors
    for fname, want_sha in ev_files.items():
        err = _check_sha256_digest(str(fname), want_sha, base_dir / str(fname))
        if err:
            errors.append(err)
    return errors


def _audit_summary_overall_counts(
    data: Mapping[str, Any],
    repro_obj: Mapping[str, Any] | None,
    *,
    require_overall: bool = True,
) -> tuple[list[str], list[str], int | None, int | None]:
    """Validate summary ``overall`` count invariants consistently for BOTH companion and standalone summaries.

    Returns ``(completion_errors, validity_errors, compass_total_attempted, browser_use_total_attempted)``.
    """
    comp_errs: list[str] = []
    val_errs: list[str] = []
    c_tot_sum: int | None = None
    b_tot_sum: int | None = None

    raw_overall = data.get("overall")
    has_overall_key = "overall" in data
    if not isinstance(raw_overall, Mapping) or not raw_overall:
        if require_overall or has_overall_key:
            msg = "missing or empty overall summary counts"
            comp_errs.append(msg)
            val_errs.append(msg)
        return comp_errs, val_errs, None, None

    c_sum = raw_overall.get("compass")
    b_sum = raw_overall.get("browser_use")
    if not isinstance(c_sum, Mapping) or not isinstance(b_sum, Mapping):
        msg = "overall summary missing compass or browser_use section"
        comp_errs.append(msg)
        val_errs.append(msg)
        return comp_errs, val_errs, None, None

    c_n = parse_nonneg_int(c_sum.get("n"))
    b_n = parse_nonneg_int(b_sum.get("n"))
    if c_n is None or b_n is None:
        msg = f"malformed overall task counts (compass={c_sum.get('n')!r}, browser_use={b_sum.get('n')!r})"
        comp_errs.append(msg)
        val_errs.append(msg)
    else:
        if c_n == 0 or b_n == 0:
            val_errs.append(f"zero graded tasks in overall summary (compass={c_n}, browser_use={b_n})")
        if c_n != b_n:
            val_errs.append(f"arm count mismatch in overall summary (compass={c_n}, browser_use={b_n})")
        if c_n == 0 or c_n != b_n:
            comp_errs.append(f"incomplete overall summary counts (compass={c_n}, browser_use={b_n})")

    for arm_label, arm_sum, arm_n in (("compass", c_sum, c_n), ("browser_use", b_sum, b_n)):
        if "total_attempted" in arm_sum and arm_sum.get("total_attempted") is not None:
            tot_v = parse_nonneg_int(arm_sum.get("total_attempted"))
            if tot_v is None:
                msg = f"malformed {arm_label}.total_attempted={arm_sum.get('total_attempted')!r}"
                comp_errs.append(msg)
                val_errs.append(msg)
            elif arm_n is not None and arm_n > tot_v:
                msg = f"impossible {arm_label} summary counts: n={arm_n} > total_attempted={tot_v}"
                comp_errs.append(msg)
                val_errs.append(msg)
            if arm_label == "compass":
                c_tot_sum = tot_v
            else:
                b_tot_sum = tot_v
        else:
            if arm_label == "compass":
                c_tot_sum = arm_n
            else:
                b_tot_sum = arm_n

        if "blocked_external" in arm_sum and arm_sum.get("blocked_external") is not None:
            blk_v = parse_nonneg_int(arm_sum.get("blocked_external"))
            tot_cur = c_tot_sum if arm_label == "compass" else b_tot_sum
            if blk_v is None:
                val_errs.append(f"malformed {arm_label}.blocked_external={arm_sum.get('blocked_external')!r}")
            elif arm_n is not None and tot_cur is not None and (arm_n + blk_v) != tot_cur:
                msg = (
                    f"inconsistent {arm_label} summary counts: "
                    f"n ({arm_n}) + blocked_external ({blk_v}) != total_attempted ({tot_cur})"
                )
                comp_errs.append(msg)
                val_errs.append(msg)

        # Require complete outcome breakdown (correct, wrong, unsure) and enforce every bound individually.
        missing_outcomes = [k for k in ("correct", "wrong", "unsure") if k not in arm_sum or arm_sum.get(k) is None]
        if missing_outcomes:
            val_errs.append(f"missing {arm_label} outcome breakdown fields: {missing_outcomes}")
        parsed_outcomes: list[int] = []
        for k in ("correct", "wrong", "unsure"):
            if k in arm_sum and arm_sum.get(k) is not None:
                ov = parse_nonneg_int(arm_sum.get(k))
                if ov is None:
                    val_errs.append(f"malformed {arm_label}.{k}={arm_sum.get(k)!r}")
                else:
                    if arm_n is not None and ov > arm_n:
                        val_errs.append(f"impossible {arm_label}.{k}={ov} > n ({arm_n})")
                    parsed_outcomes.append(ov)
        if arm_n is not None and parsed_outcomes:
            if sum(parsed_outcomes) > arm_n:
                val_errs.append(f"impossible {arm_label} outcome sum {sum(parsed_outcomes)} > n ({arm_n})")
            elif not missing_outcomes and len(parsed_outcomes) == 3 and sum(parsed_outcomes) != arm_n:
                val_errs.append(
                    f"inconsistent {arm_label} outcome breakdown: sum({parsed_outcomes}) != n ({arm_n})"
                )

    if c_tot_sum is not None and b_tot_sum is not None and c_tot_sum != b_tot_sum:
        msg = f"arm total_attempted mismatch in overall summary (compass={c_tot_sum}, browser_use={b_tot_sum})"
        comp_errs.append(msg)
        val_errs.append(msg)

    if "added_wrong" in raw_overall and raw_overall.get("added_wrong") is not None:
        aw_got = _parse_signed_int(raw_overall.get("added_wrong"))
        c_wr = parse_nonneg_int(c_sum.get("wrong"))
        b_wr = parse_nonneg_int(b_sum.get("wrong"))
        if aw_got is None:
            val_errs.append(f"malformed overall.added_wrong={raw_overall.get('added_wrong')!r}")
        elif c_wr is not None and b_wr is not None and aw_got != (c_wr - b_wr):
            val_errs.append(
                f"inconsistent overall.added_wrong={aw_got} != compass.wrong ({c_wr}) - browser_use.wrong ({b_wr})"
            )

    raw_val = data.get("validity")
    if isinstance(raw_val, Mapping):
        if "eligible_pairs" in raw_val and raw_val.get("eligible_pairs") is not None:
            ev_p = parse_nonneg_int(raw_val.get("eligible_pairs"))
            if ev_p is None:
                val_errs.append(f"malformed validity.eligible_pairs={raw_val.get('eligible_pairs')!r}")
            elif c_n is not None and ev_p != c_n:
                val_errs.append(f"inconsistent validity.eligible_pairs={ev_p} != overall.compass.n ({c_n})")
        if "matched_pairs" in raw_val and raw_val.get("matched_pairs") is not None:
            mp = parse_nonneg_int(raw_val.get("matched_pairs"))
            if mp is None:
                val_errs.append(f"malformed validity.matched_pairs={raw_val.get('matched_pairs')!r}")
            elif c_tot_sum is not None and mp != c_tot_sum:
                val_errs.append(f"inconsistent validity.matched_pairs={mp} != overall.compass.total_attempted ({c_tot_sum})")
        if "excluded_pairs" in raw_val and raw_val.get("excluded_pairs") is not None:
            ex_p = parse_nonneg_int(raw_val.get("excluded_pairs"))
            if ex_p is None:
                val_errs.append(f"malformed validity.excluded_pairs={raw_val.get('excluded_pairs')!r}")
            elif c_tot_sum is not None and c_n is not None and ex_p != (c_tot_sum - c_n):
                val_errs.append(
                    f"inconsistent validity.excluded_pairs={ex_p} != total_attempted - n ({c_tot_sum - c_n})"
                )

    b_calls_raw = b_sum.get("model_calls")
    b_calls = parse_nonneg_int(b_calls_raw)
    if b_calls_raw is not None and b_calls is None:
        val_errs.append(f"malformed browser_use.model_calls={b_calls_raw!r}")
    elif b_calls == 0 and (b_n or 0) > 0:
        val_errs.append(f"model-driven baseline browser_use recorded 0 model calls across {b_n} tasks")

    if repro_obj is not None:
        comp_meta = repro_obj.get("completed_rows")
        comp_int = parse_nonneg_int(comp_meta) if comp_meta is not None else None
        if comp_meta is not None:
            if comp_int is None:
                msg = f"malformed reproducibility completed_rows={comp_meta!r}"
                comp_errs.append(msg)
                val_errs.append(msg)
            elif c_tot_sum is not None and b_tot_sum is not None and comp_int != (c_tot_sum + b_tot_sum):
                msg = (
                    f"reproducibility completed_rows ({comp_int}) != "
                    f"overall total attempted rows ({c_tot_sum + b_tot_sum})"
                )
                comp_errs.append(msg)
                val_errs.append(msg)
        exp_meta = repro_obj.get("expected_task_count")
        if exp_meta is not None:
            exp_int = parse_nonneg_int(exp_meta)
            if exp_int is None:
                msg = f"malformed reproducibility expected_task_count={exp_meta!r}"
                comp_errs.append(msg)
                val_errs.append(msg)
            else:
                if c_tot_sum is not None and b_tot_sum is not None and (c_tot_sum + b_tot_sum) < exp_int:
                    msg = f"overall total rows ({c_tot_sum + b_tot_sum}) < expected_task_count ({exp_int})"
                    comp_errs.append(msg)
                    val_errs.append(msg)
                if comp_int is not None and comp_int < exp_int:
                    msg = f"reproducibility completed_rows ({comp_int}) < expected_task_count ({exp_int})"
                    comp_errs.append(msg)
                    val_errs.append(msg)

    return comp_errs, val_errs, c_tot_sum, b_tot_sum


def _reconcile_summary_with_jsonl(
    summary_data: Mapping[str, Any],
    c_rows: Sequence[Mapping[str, Any]],
    b_rows: Sequence[Mapping[str, Any]],
) -> list[str]:
    """Recompute eligible paired counts & outcomes from raw JSONL rows and compare against ``overall`` and ``validity``."""
    c_by = {k: r for r in c_rows if (k := _row_task_key(r)) is not None}
    b_by = {k: r for r in b_rows if (k := _row_task_key(r)) is not None}
    shared = set(c_by) & set(b_by)
    eligible = {
        k for k in shared
        if not is_excluded_pair_row(c_by[k], arm_name="compass")
        and not is_excluded_pair_row(b_by[k], arm_name="browser_use")
    }

    errors: list[str] = []
    raw_overall = summary_data.get("overall")
    if isinstance(raw_overall, Mapping):
        c_sum = raw_overall.get("compass")
        b_sum = raw_overall.get("browser_use")
        if isinstance(c_sum, Mapping) and isinstance(b_sum, Mapping):
            arm_wrong: dict[str, int] = {}
            for arm_label, arm_sum, arm_by in (("compass", c_sum, c_by), ("browser_use", b_sum, b_by)):
                wrong_cnt = sum(arm_by[k].get("grade") == "wrong" for k in eligible)
                arm_wrong[arm_label] = wrong_cnt
                expected = {
                    "n": len(eligible),
                    "total_attempted": len(arm_by),
                    "blocked_external": len(arm_by) - len(eligible),
                    "correct": sum(arm_by[k].get("grade") == "correct" for k in eligible),
                    "wrong": wrong_cnt,
                    "unsure": sum(arm_by[k].get("grade") == "unsure" for k in eligible),
                }
                call_vals = [parse_nonneg_int(arm_by[k].get("model_calls")) for k in eligible]
                if all(v is not None for v in call_vals):
                    expected["model_calls"] = sum(v for v in call_vals if v is not None)
                for field_name, want_val in expected.items():
                    if field_name in arm_sum and arm_sum.get(field_name) is not None:
                        got_val = parse_nonneg_int(arm_sum.get(field_name))
                        if got_val != want_val:
                            errors.append(
                                f"companion summary {arm_label}.{field_name}={arm_sum.get(field_name)!r} "
                                f"contradicts JSONL evidence ({want_val})"
                            )

            if "added_wrong" in raw_overall and raw_overall.get("added_wrong") is not None:
                want_aw = arm_wrong["compass"] - arm_wrong["browser_use"]
                got_aw = _parse_signed_int(raw_overall.get("added_wrong"))
                if got_aw != want_aw:
                    errors.append(
                        f"companion summary overall.added_wrong={raw_overall.get('added_wrong')!r} "
                        f"contradicts JSONL evidence ({want_aw})"
                    )

            want_lost = sum(b_by[k].get("grade") == "correct" and c_by[k].get("grade") != "correct" for k in eligible)
            want_rec = sum(b_by[k].get("grade") != "correct" and c_by[k].get("grade") == "correct" for k in eligible)
            for key_name, want_val in (("baseline_successes_lost", want_lost), ("baseline_failures_recovered", want_rec)):
                if key_name in raw_overall and raw_overall.get(key_name) is not None:
                    got_val = parse_nonneg_int(raw_overall.get(key_name))
                    if got_val != want_val:
                        errors.append(
                            f"companion summary overall.{key_name}={raw_overall.get(key_name)!r} "
                            f"contradicts JSONL evidence ({want_val})"
                        )

    raw_val = summary_data.get("validity")
    if isinstance(raw_val, Mapping):
        for vkey, want_v in (
            ("matched_pairs", len(shared)),
            ("eligible_pairs", len(eligible)),
            ("excluded_pairs", len(shared) - len(eligible)),
        ):
            if vkey in raw_val and raw_val.get(vkey) is not None:
                got_v = parse_nonneg_int(raw_val.get(vkey))
                if got_v != want_v:
                    errors.append(
                        f"companion summary validity.{vkey}={raw_val.get(vkey)!r} "
                        f"contradicts JSONL evidence ({want_v})"
                    )
    return errors


def _verify_blind_jsonl_integrity(
    jsonl_path: Path,
    *,
    actual_row_count: int,
    c_rows: Sequence[Mapping[str, Any]] = (),
    b_rows: Sequence[Mapping[str, Any]] = (),
    repro: Mapping[str, Any] | None = None,
    summary_data: Mapping[str, Any] | None = None,
) -> list[str]:
    """Check paired blind JSONL row count, ALL listed evidence SHA-256s, and companion summary reconciliation."""
    errors: list[str] = []
    if isinstance(repro, Mapping):
        errors.extend(
            verify_directory_artifact_integrity(
                jsonl_path.parent,
                rows_path=jsonl_path,
                actual_row_count=actual_row_count,
                meta=repro,
            )
        )
        for ev_err in _verify_listed_evidence_files(jsonl_path.parent, repro):
            if ev_err not in errors and not (jsonl_path.name in ev_err and any("sha256 mismatch" in e for e in errors)):
                errors.append(ev_err)
    if isinstance(summary_data, Mapping):
        s_comp, s_val, c_tot, b_tot = _audit_summary_overall_counts(
            summary_data, repro, require_overall=("overall" in summary_data or "bars" in summary_data)
        )
        for err in [*s_comp, *s_val]:
            if err not in errors:
                errors.append(err)
        if c_tot is not None and b_tot is not None and (c_tot + b_tot) != actual_row_count:
            errors.append(
                f"{jsonl_path.name}: actual row count {actual_row_count} != summary overall total {c_tot + b_tot}"
            )
        for rec_err in _reconcile_summary_with_jsonl(summary_data, c_rows, b_rows):
            if rec_err not in errors:
                errors.append(rec_err)
    return errors


def _validate_paired_jsonl_path(
    jsonl_path: Path,
    *,
    repro: Mapping[str, Any] | None = None,
    summary_data: Mapping[str, Any] | None = None,
    meta_errors: Sequence[str] = (),
) -> dict[str, Any]:
    rows = [json.loads(line) for line in jsonl_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    arms = sorted({_row_declared_arm(r) for r in rows if _row_declared_arm(r)})
    if "compass" not in arms or "browser_use" not in arms:
        return {
            "completed": False,
            "valid": False,
            "publishable": False,
            "completion_reasons": [f"unsupported jsonl arms for paired validation: {arms}"],
            "validity_reasons": [f"unsupported jsonl arms for paired validation: {arms}"],
            "publishability_reasons": [f"unsupported jsonl arms for paired validation: {arms}"],
        }
    c_rows = [r for r in rows if _row_declared_arm(r) == "compass"]
    b_rows = [r for r in rows if _row_declared_arm(r) == "browser_use"]
    trunc_errors = _verify_blind_jsonl_integrity(
        jsonl_path,
        actual_row_count=len(rows),
        c_rows=c_rows,
        b_rows=b_rows,
        repro=repro,
        summary_data=summary_data,
    )
    other_rows = [r for r in rows if _row_declared_arm(r) not in ("compass", "browser_use")]
    if other_rows:
        trunc_errors.append(f"{jsonl_path.name}: {len(other_rows)} row(s) with unrecognized or missing arm")
    # Infer schema strictly from structural identity keys (never from timing/call field names,
    # so renaming `elapsed_s` -> `s` or `model_calls` -> `calls` can never bypass schema checks).
    is_blind_schema = any(("task_id" in r or "phase" in r) for r in rows) or (
        isinstance(summary_data, Mapping) and "overall" in summary_data
    )
    req_timing = "elapsed_s" if is_blind_schema else "s"
    req_calls = "model_calls" if is_blind_schema else "calls"
    result = validate_paired_rows(
        c_rows,
        b_rows,
        treatment_arm="compass",
        baseline_arm="browser_use",
        baseline_expect_model_calls=True,
        treatment_expect_model_calls=False,
        require_treatment_call_telemetry=True,
        required_calls_field=req_calls,
        require_status=True,
        require_cost=True,
        required_timing_field=req_timing,
        require_grade=True,
        require_answer_field=True,
        reproducibility=repro,
        metadata_errors=meta_errors,
        truncation_errors=trunc_errors,
    )
    if isinstance(summary_data, Mapping):
        raw_val = summary_data.get("validity") if isinstance(summary_data.get("validity"), Mapping) else {}
        summary_completed_false = summary_data.get("completed") is False or raw_val.get("completed") is False
        summary_valid_false = summary_data.get("valid") is False or raw_val.get("valid") is False
        if summary_completed_false:
            result["completed"] = False
            result["publishable"] = False
            for r in raw_val.get("completion_reasons") or ["companion summary completed flag is False"]:
                s = str(r)
                if s not in result["completion_reasons"]:
                    result["completion_reasons"].append(s)
                if s not in result["publishability_reasons"]:
                    result["publishability_reasons"].append(s)
        if summary_valid_false:
            result["valid"] = False
            result["publishable"] = False
            for r in raw_val.get("validity_reasons") or ["companion summary valid flag is False"]:
                s = str(r)
                if s not in result["validity_reasons"]:
                    result["validity_reasons"].append(s)
                if s not in result["publishability_reasons"]:
                    result["publishability_reasons"].append(s)
    return result


def _find_companion_paired_jsonl(summary_path: Path, repro: Mapping[str, Any] | None) -> tuple[Path | None, list[str]]:
    """Locate the companion paired .jsonl for a summary JSON and verify EVERY listed evidence file."""
    candidate: Path | None = None
    if summary_path.name.endswith(".summary.json"):
        cand = summary_path.with_name(summary_path.name[: -len(".summary.json")] + ".jsonl")
        if cand.is_file():
            candidate = cand

    if isinstance(repro, Mapping) and isinstance(repro.get("evidence_hashes"), Mapping):
        ev_files = repro["evidence_hashes"].get("files")
        if isinstance(ev_files, Mapping):
            for fname in ev_files:
                fp = summary_path.parent / str(fname)
                if str(fname).endswith(".jsonl") and not str(fname).startswith("learning_") and fp.is_file() and candidate is None:
                    candidate = fp
    errors = _verify_listed_evidence_files(summary_path.parent, repro)
    return candidate, errors


def validate_report_file(path: Path | str) -> dict[str, Any]:
    """Dispatch validation across supported benchmark report formats (.json summaries and .jsonl rows)."""
    p = Path(path)
    if p.suffix.lower() == ".jsonl":
        sibling_summary = p.with_suffix(".summary.json")
        repro: Mapping[str, Any] | None = None
        summary_data: Mapping[str, Any] | None = None
        meta_errors: list[str] = []
        if sibling_summary.is_file():
            try:
                loaded = json.loads(sibling_summary.read_text(encoding="utf-8"))
                if not isinstance(loaded, Mapping):
                    meta_errors.append(f"{sibling_summary}: summary JSON root is not an object")
                else:
                    summary_data = loaded
                    raw_repro = loaded.get("reproducibility")
                    if isinstance(raw_repro, Mapping):
                        repro = raw_repro
                    elif raw_repro is not None:
                        meta_errors.append(f"{sibling_summary}: reproducibility field is not an object")
            except Exception as exc:  # noqa: BLE001
                meta_errors.append(f"{sibling_summary}: {type(exc).__name__}: {exc}")
        res = _validate_paired_jsonl_path(p, repro=repro, summary_data=summary_data, meta_errors=meta_errors)
        schema = "paired_jsonl" if not any("unsupported jsonl arms" in r for r in res.get("validity_reasons", [])) else "unknown_jsonl"
        return {"schema": schema, **res}

    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, Mapping):
        return {
            "schema": "invalid_json",
            "completed": False,
            "valid": False,
            "publishable": False,
            "validity_reasons": ["report JSON root must be an object"],
            "publishability_reasons": ["report JSON root must be an object"],
        }

    if isinstance(data.get("records"), list):
        return {"schema": "compass_first_report", **validate_compass_first_report(data)}

    has_embedded_validity = isinstance(data.get("validity"), Mapping) and "valid" in data["validity"]
    has_blind_summary = isinstance(data.get("overall"), Mapping) and isinstance(data.get("bars"), Mapping)

    if has_embedded_validity or has_blind_summary:
        schema_name = "embedded_validity_report" if has_embedded_validity else "blind_summary"
        raw_repro = data.get("reproducibility")
        repro_obj = raw_repro if isinstance(raw_repro, Mapping) else None
        meta_errors_s: list[str] = []
        if raw_repro is not None and repro_obj is None:
            meta_errors_s.append("reproducibility field is not a JSON object")

        companion_jsonl, ev_errors = _find_companion_paired_jsonl(p, repro_obj)
        if companion_jsonl is not None:
            reval = _validate_paired_jsonl_path(
                companion_jsonl,
                repro=repro_obj,
                summary_data=data,
                meta_errors=[*meta_errors_s, *ev_errors],
            )
            return {"schema": schema_name, **reval}

        val_reasons: list[str] = []
        pub_reasons: list[str] = []
        comp_reasons: list[str] = []
        cached = data.get("validity") if has_embedded_validity else {}
        if isinstance(cached, Mapping):
            comp_reasons.extend(str(r) for r in (cached.get("completion_reasons") or []))
            val_reasons.extend(str(r) for r in (cached.get("validity_reasons") or []))
            pub_reasons.extend(str(r) for r in (cached.get("publishability_reasons") or []))
            if cached.get("completed") is False and not comp_reasons:
                comp_reasons.append("embedded validity marked completed=False")
            if cached.get("valid") is False and not val_reasons:
                val_reasons.append("embedded validity marked valid=False")
        for err in ev_errors:
            comp_reasons.append(err)
            val_reasons.append(err)

        s_comp, s_val, _, _ = _audit_summary_overall_counts(
            data, repro_obj, require_overall=True
        )
        comp_reasons.extend(s_comp)
        val_reasons.extend(s_val)

        if repro_obj is not None:
            ev_obj = repro_obj.get("evidence_hashes")
            ev_files = ev_obj.get("files") if isinstance(ev_obj, Mapping) else None
            if not isinstance(ev_files, Mapping) or len(ev_files) == 0:
                pub_reasons.append("missing evidence_hashes in reproducibility metadata for standalone summary")

        rv, rp = _audit_reproducibility_list(
            [repro_obj] if repro_obj is not None else [],
            metadata_errors=meta_errors_s,
        )
        val_reasons.extend(rv)
        pub_reasons.extend(rp)

        comp_reasons = list(dict.fromkeys(comp_reasons))
        val_reasons = list(dict.fromkeys(val_reasons))
        completed = len(comp_reasons) == 0 and (data.get("completed") is not False)
        valid = len(val_reasons) == 0 and (data.get("valid") is not False)
        pub_reasons = list(dict.fromkeys([*comp_reasons, *val_reasons, *pub_reasons]))
        return {
            "schema": schema_name,
            "completed": completed,
            "valid": valid,
            "publishable": completed and valid and not pub_reasons,
            "completion_reasons": comp_reasons,
            "validity_reasons": val_reasons,
            "publishability_reasons": pub_reasons,
        }

    return {
        "schema": "unsupported",
        "completed": False,
        "valid": False,
        "publishable": False,
        "validity_reasons": ["unsupported report schema (expected CompassFirst records, blind summary, or embedded validity)"],
        "publishability_reasons": ["unsupported report schema"],
    }


@dataclass
class PreflightResult:
    ok: bool
    checks: dict[str, dict[str, Any]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "checks": self.checks,
            "errors": self.errors,
            "warnings": self.warnings,
        }


class PreflightError(RuntimeError):
    """Raised when a strict pre-run benchmark preflight check fails."""


def _read_ledger_committed_usd(data: Mapping[str, Any]) -> tuple[float, float, float | None]:
    """Read both Compass SpendLedger (`spent_usd` + `reservations`) and legacy ledgers (`running_total_usd`)."""
    if "spent_usd" in data:
        spent = float(data.get("spent_usd") or 0.0)
    else:
        spent = float(data.get("running_total_usd") or data.get("total_usd") or 0.0)
    reservations = data.get("reservations")
    if isinstance(reservations, Mapping):
        reserved = sum(float(v or 0.0) for v in reservations.values())
    else:
        reserved = 0.0
    ledger_cap = float(data["cap_usd"]) if data.get("cap_usd") is not None else None
    return round(spent, 6), round(reserved, 6), ledger_cap


def preflight_check(
    *,
    tasks_path: Path | str | None = None,
    manifest_sha256_path: Path | str | None = None,
    outdir: Path | str | None = None,
    ledger_path: Path | str | None = None,
    cap_usd: float | None = None,
    require_api_key: bool = False,
    require_browser: bool = False,
    require_browser_use: bool = False,
    require_packages: Sequence[str] = (),
    strict: bool = False,
) -> PreflightResult:
    """Run a zero-spend execution preflight before starting a live benchmark."""
    checks: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    warnings: list[str] = []

    if tasks_path is not None:
        tp = Path(tasks_path)
        if not tp.is_file():
            checks["tasks_file"] = {"ok": False, "path": str(tp)}
            errors.append(f"tasks file does not exist: {tp}")
        else:
            sha = hashlib.sha256(tp.read_bytes()).hexdigest()
            checks["tasks_file"] = {"ok": True, "path": str(tp), "sha256": sha}

    if manifest_sha256_path is not None:
        mp = Path(manifest_sha256_path)
        if not mp.is_file():
            checks["manifest"] = {"ok": False, "path": str(mp)}
            errors.append(f"manifest sha256 file does not exist: {mp}")
        else:
            mismatches: list[str] = []
            verified = 0
            for raw in mp.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not line:
                    continue
                parts = line.split()
                if len(parts) < 2:
                    continue
                expected, fname = parts[0], parts[1]
                target = mp.parent / fname
                if not target.is_file():
                    mismatches.append(f"{fname}: missing")
                else:
                    actual = hashlib.sha256(target.read_bytes()).hexdigest()
                    if actual != expected:
                        mismatches.append(f"{fname}: expected {expected[:12]} got {actual[:12]}")
                    else:
                        verified += 1
            ok_m = not mismatches and verified > 0
            checks["manifest"] = {"ok": ok_m, "verified_files": verified, "mismatches": mismatches}
            if not ok_m:
                errors.append(f"manifest verification failed: {mismatches or 'empty manifest'}")

    if outdir is not None:
        od = Path(outdir)
        try:
            od.mkdir(parents=True, exist_ok=True)
            probe = od / ".preflight_write_test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            checks["outdir"] = {"ok": True, "path": str(od)}
        except OSError as exc:
            checks["outdir"] = {"ok": False, "path": str(od), "error": str(exc)}
            errors.append(f"output directory not writable ({od}): {exc}")

    if ledger_path is not None:
        lp = Path(ledger_path)
        if lp.is_file():
            try:
                data = json.loads(lp.read_text(encoding="utf-8"))
                spent, reserved, ledger_cap = _read_ledger_committed_usd(data)
                committed = round(spent + reserved, 6)
                effective_cap = cap_usd if cap_usd is not None else ledger_cap
                if effective_cap is not None and committed >= effective_cap:
                    checks["spend_ledger"] = {
                        "ok": False,
                        "path": str(lp),
                        "spent_usd": spent,
                        "reserved_usd": reserved,
                        "committed_usd": committed,
                        "cap_usd": effective_cap,
                        "remaining_usd": 0.0,
                    }
                    errors.append(
                        f"spend ledger already at/above cap (spent=${spent:.4f} + reserved=${reserved:.4f} "
                        f"= ${committed:.4f} >= ${effective_cap:.4f})"
                    )
                else:
                    rem = round(max(0.0, effective_cap - committed), 6) if effective_cap is not None else None
                    checks["spend_ledger"] = {
                        "ok": True,
                        "path": str(lp),
                        "spent_usd": spent,
                        "reserved_usd": reserved,
                        "committed_usd": committed,
                        "cap_usd": effective_cap,
                        "remaining_usd": rem,
                    }
            except Exception as exc:  # noqa: BLE001
                checks["spend_ledger"] = {"ok": False, "path": str(lp), "error": str(exc)}
                errors.append(f"spend ledger unreadable ({lp}): {exc}")
        else:
            checks["spend_ledger"] = {"ok": True, "path": str(lp), "exists": False}
            warnings.append(f"spend ledger does not exist yet (will be created): {lp}")

    if require_api_key:
        has_key = bool((os.environ.get("OPENAI_API_KEY") or "").strip())
        if not has_key:
            try:
                from compass.spend import resolve_openai_key

                has_key = bool(resolve_openai_key())
            except Exception:  # noqa: BLE001
                has_key = False
        checks["api_key"] = {"ok": has_key}
        if not has_key:
            errors.append("OPENAI_API_KEY is required for model-driven benchmark arms but was not found")

    if require_browser:
        browser_ok = False
        browser_detail = ""
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as p:
                exe = p.chromium.executable_path
                browser_ok = bool(exe and Path(exe).is_file())
                browser_detail = str(exe or "")
        except Exception as exc:  # noqa: BLE001
            browser_detail = f"{type(exc).__name__}: {exc}"
        checks["browser"] = {"ok": browser_ok, "detail": browser_detail}
        if not browser_ok:
            errors.append(f"Playwright Chromium unavailable: {browser_detail}")

    needed_pkgs = list(require_packages)
    if require_browser_use:
        for pkg in ("browser_use", "openai"):
            if pkg not in needed_pkgs:
                needed_pkgs.append(pkg)
    if needed_pkgs:
        pkg_status: dict[str, bool] = {}
        missing_pkgs: list[str] = []
        for mod_name in needed_pkgs:
            found = importlib.util.find_spec(mod_name) is not None
            pkg_status[mod_name] = found
            if not found:
                missing_pkgs.append(mod_name)
        checks["packages"] = {"ok": not missing_pkgs, "modules": pkg_status}
        if missing_pkgs:
            errors.append(f"required benchmark dependencies missing: {', '.join(missing_pkgs)}")

    res = PreflightResult(ok=len(errors) == 0, checks=checks, errors=errors, warnings=warnings)
    if strict and not res.ok:
        raise PreflightError("; ".join(errors))
    return res


def _cli(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print("usage: python -m benchmarks.integrity <report.json|rows.jsonl> [...]", file=sys.stderr)
        return 2
    all_valid = True
    for raw in args:
        path = Path(raw)
        verdict = validate_report_file(path)
        print(json.dumps({"file": str(path), **verdict}, indent=2, ensure_ascii=False))
        if not verdict.get("valid"):
            all_valid = False
    return 0 if all_valid else 1


if __name__ == "__main__":
    raise SystemExit(_cli())
