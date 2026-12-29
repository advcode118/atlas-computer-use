"""Benchmark integrity validation, zero-call detection, and pre-run preflight checks.

Separates three distinct properties that must never be conflated:
  - ``completed``: all expected tasks/replicates finished with matching task identities across arms and no abort.
  - ``valid``: execution actually happened (no zero-call LLM baseline, no about:blank/empty-evidence failures,
    no invalid_run rows, infrastructure failures separated from genuine agent abstentions).
  - ``publishable``: completed, valid, clean reproducibility state (or explicitly verified manifest/repro),
    and no unresolved infrastructure failure storm.

Zero paid calls. Works offline on actions_v1, agent_v1, blind_v1..v4, and legacy compass_first_paired_v1 reports.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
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

# Arms that are expected to invoke an LLM on every task (a 0-call result with no answer is an execution bug).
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
    r"invalid_run|connection refused|econnrefused|session_lost|server ended|brokenpipe|memoryerror|oserror",
    re.I,
)


def _row_task_key(row: Mapping[str, Any]) -> str:
    """Stable task identity key across benchmark schemas."""
    rep = row.get("replicate")
    tid = row.get("id") or row.get("task_id")
    if tid:
        return f"r{rep}:{tid}" if rep is not None else str(tid)
    site_id = row.get("site_id") or row.get("domain") or ""
    phase = row.get("phase") or row.get("role") or ""
    task = row.get("task") or ""
    base = f"{site_id}|{phase}|{task}"
    return f"r{rep}:{base}" if rep is not None else base


def _row_model_calls(row: Mapping[str, Any]) -> int | None:
    """Extract model call count across schemas (returns None only if the schema omits call counters)."""
    for key in ("model_calls", "calls", "turns"):
        if key in row and row[key] is not None:
            try:
                return int(row[key])
            except (TypeError, ValueError):
                return 0
    return None


def _row_steps(row: Mapping[str, Any]) -> int | None:
    for key in ("steps", "steps_ok", "tool_calls"):
        if key in row and row[key] is not None:
            try:
                return int(row[key])
            except (TypeError, ValueError):
                return 0
    return None


def _row_landed_url(row: Mapping[str, Any]) -> str:
    for key in ("landed_url", "final_url", "url"):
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


def classify_row_outcome(row: Mapping[str, Any], *, arm_name: str = "") -> str:
    """Separate infrastructure failures from external site blocks, wrong answers, and genuine abstentions."""
    arm = (arm_name or str(row.get("arm") or row.get("server") or "")).strip().lower()
    status = str(row.get("status") or "").strip().lower()
    grade = str(row.get("grade") or "").strip().lower()
    source = str(row.get("source") or "").strip().lower()
    reason = _row_reason_text(row)
    landed = _row_landed_url(row)
    calls = _row_model_calls(row)
    steps = _row_steps(row)
    correct = bool(row.get("correct")) or grade == "correct"
    wrong = bool(row.get("wrong")) or grade == "wrong"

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
    if arm in MODEL_DRIVEN_ARMS and calls == 0 and not row.get("answer"):
        return "infrastructure_failure"
    if row.get("used_fallback") and calls == 0 and not row.get("answer"):
        return "infrastructure_failure"
    if _EXTERNAL_BLOCK_RE.search(reason) and not row.get("answer"):
        return "external_block"
    if wrong:
        return "wrong_answer"
    return "genuine_abstention"


def _audit_arm_rows(
    rows: Sequence[Mapping[str, Any]],
    *,
    arm_name: str,
    expect_model_calls: bool,
) -> dict[str, Any]:
    """Audit one arm's rows for zero-call defects, blank pages, empty evidence, and infra failures."""
    n = len(rows)
    zero_call_rows: list[str] = []
    blank_page_rows: list[str] = []
    empty_evidence_rows: list[str] = []
    invalid_run_rows: list[str] = []
    infra_failure_rows: list[str] = []
    external_block_rows: list[str] = []
    genuine_abstention_rows: list[str] = []
    evidence_hashes: list[tuple[str, str]] = []  # (domain_or_url, sha256)
    seen_keys: dict[str, int] = {}

    total_calls = 0
    calls_present = 0

    for row in rows:
        key = _row_task_key(row)
        seen_keys[key] = seen_keys.get(key, 0) + 1

        calls = _row_model_calls(row)
        steps = _row_steps(row)
        landed = _row_landed_url(row)
        start_url = str(row.get("start_url") or "").strip().lower()
        source = str(row.get("source") or "").strip().lower()
        status = str(row.get("status") or "").strip().lower()
        ev_sha = str(row.get("evidence_sha256") or "").strip().lower()

        if calls is not None:
            calls_present += 1
            total_calls += calls

        if status == "invalid_run" or source == "invalid_run":
            invalid_run_rows.append(key)

        # Zero-call check:
        # 1) Expected model-driven baseline arm (browser_use, playwright MCP, etc.)
        # 2) Any treatment row that explicitly invoked a model-driven fallback (used_fallback=True)
        # Never flag legitimate zero-call replays on the treatment arm.
        is_reused_zero_call = bool(row.get("reused") or row.get("reused_method")) or source in ZERO_CALL_ALLOWED_SOURCES
        if expect_model_calls and calls == 0:
            zero_call_rows.append(key)
        elif not expect_model_calls and row.get("used_fallback") and calls == 0 and not is_reused_zero_call:
            zero_call_rows.append(key)

        # Blank-page check: landed on about:blank with zero steps or while targeting a real http(s) URL.
        if landed == "about:blank" and (start_url.startswith(("http://", "https://")) or steps == 0 or not row.get("answer")):
            blank_page_rows.append(key)

        # Evidence check: empty/blank HTML evidence hash when evidence hashes are recorded.
        if ev_sha:
            if ev_sha in BLANK_HTML_SHA256S:
                empty_evidence_rows.append(key)
            evidence_hashes.append((str(row.get("domain") or row.get("site_id") or key), ev_sha))

        outcome = classify_row_outcome(row, arm_name=arm_name)
        if outcome == "infrastructure_failure":
            infra_failure_rows.append(key)
        elif outcome == "external_block":
            external_block_rows.append(key)
        elif outcome == "genuine_abstention":
            genuine_abstention_rows.append(key)

    duplicate_keys = sorted(k for k, count in seen_keys.items() if count > 1)

    # Detect identical evidence hash across >= 3 distinct domains/sites (classic blank-page capture artifact).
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
        "expect_model_calls": expect_model_calls,
        "total_model_calls": total_calls,
        "all_zero_calls": all_zero_calls,
        "zero_call_rows": zero_call_rows,
        "blank_page_rows": blank_page_rows,
        "empty_evidence_rows": empty_evidence_rows,
        "identical_evidence_across_sites": identical_evidence_across_sites,
        "invalid_run_rows": invalid_run_rows,
        "duplicate_task_keys": duplicate_keys,
        "infrastructure_failures": len(infra_failure_rows),
        "infrastructure_failure_rows": infra_failure_rows,
        "external_blocks": len(external_block_rows),
        "genuine_abstentions": len(genuine_abstention_rows),
        "task_keys": sorted(seen_keys),
    }


def validate_paired_rows(
    treatment_rows: Sequence[Mapping[str, Any]],
    baseline_rows: Sequence[Mapping[str, Any]],
    *,
    treatment_arm: str = "compass",
    baseline_arm: str = "browser_use",
    expected_task_keys: Sequence[str] | None = None,
    baseline_expect_model_calls: bool | None = None,
    treatment_expect_model_calls: bool = False,
    aborted_error: str | None = None,
    reproducibility: Mapping[str, Any] | None = None,
    max_infra_failure_rate: float = 0.25,
) -> dict[str, Any]:
    """Validate a paired benchmark comparison and return separate ``completed``, ``valid``, ``publishable`` flags."""
    if baseline_expect_model_calls is None:
        baseline_expect_model_calls = baseline_arm.strip().lower() in MODEL_DRIVEN_ARMS

    t_audit = _audit_arm_rows(
        treatment_rows,
        arm_name=treatment_arm,
        expect_model_calls=treatment_expect_model_calls,
    )
    b_audit = _audit_arm_rows(
        baseline_rows,
        arm_name=baseline_arm,
        expect_model_calls=baseline_expect_model_calls,
    )

    t_keys = set(t_audit["task_keys"])
    b_keys = set(b_audit["task_keys"])
    matched_keys = sorted(t_keys & b_keys)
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
    if not treatment_rows or not baseline_rows:
        completion_reasons.append(
            f"missing arm records ({treatment_arm}={len(treatment_rows)}, {baseline_arm}={len(baseline_rows)})"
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

    # Validity checks: execution actually happened and produced trustworthy paired data.
    if len(matched_keys) == 0:
        validity_reasons.append("zero matched task identities between arms")
    if only_in_treatment or only_in_baseline:
        validity_reasons.append(
            f"mismatched task identities between arms (only_{treatment_arm}={len(only_in_treatment)}, "
            f"only_{baseline_arm}={len(only_in_baseline)})"
        )
    if t_audit["duplicate_task_keys"] or b_audit["duplicate_task_keys"]:
        validity_reasons.append("duplicate task identities detected within an arm")
    if b_audit["all_zero_calls"]:
        validity_reasons.append(
            f"model-driven baseline {baseline_arm!r} recorded 0 model calls across all {b_audit['count']} rows"
        )
    elif b_audit["zero_call_rows"]:
        validity_reasons.append(
            f"model-driven baseline {baseline_arm!r} had {len(b_audit['zero_call_rows'])} row(s) with 0 model calls"
        )
    if t_audit["zero_call_rows"]:
        validity_reasons.append(
            f"{treatment_arm!r} fallback recorded 0 model calls on {len(t_audit['zero_call_rows'])} row(s)"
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

    valid = len(validity_reasons) == 0

    # Publishability: stricter than validity (must also be completed, clean tree if repro recorded, zero infra errors).
    if not completed:
        publishability_reasons.extend(completion_reasons)
    if not valid:
        publishability_reasons.extend(validity_reasons)
    if t_audit["infrastructure_failures"] > 0 or b_audit["infrastructure_failures"] > 0:
        publishability_reasons.append(
            f"unresolved infrastructure failures ({treatment_arm}={t_audit['infrastructure_failures']}, "
            f"{baseline_arm}={b_audit['infrastructure_failures']})"
        )
    if reproducibility is not None:
        if reproducibility.get("working_tree_dirty"):
            publishability_reasons.append("working tree was dirty during benchmark run")
        if not reproducibility.get("git_commit") or reproducibility.get("git_commit") == "unknown":
            publishability_reasons.append("missing git_commit in reproducibility metadata")
        if not reproducibility.get("working_tree_fingerprint"):
            publishability_reasons.append("missing working_tree_fingerprint in reproducibility metadata")

    # Preserve order while deduplicating publishability reasons.
    seen_pub: set[str] = set()
    dedup_pub: list[str] = []
    for r in publishability_reasons:
        if r not in seen_pub:
            seen_pub.add(r)
            dedup_pub.append(r)

    publishable = completed and valid and len(dedup_pub) == 0

    return {
        "completed": completed,
        "valid": valid,
        "publishable": publishable,
        "matched_pairs": len(matched_keys),
        "completion_reasons": completion_reasons,
        "validity_reasons": validity_reasons,
        "publishability_reasons": dedup_pub,
        "task_identity_check": {
            "matched": len(matched_keys),
            f"only_in_{treatment_arm}": only_in_treatment,
            f"only_in_{baseline_arm}": only_in_baseline,
            f"missing_expected_{treatment_arm}": missing_expected_treatment,
            f"missing_expected_{baseline_arm}": missing_expected_baseline,
        },
        "arms": {
            treatment_arm: {k: v for k, v in t_audit.items() if k != "task_keys"},
            baseline_arm: {k: v for k, v in b_audit.items() if k != "task_keys"},
        },
    }


def validate_compass_first_report(report: Mapping[str, Any]) -> dict[str, Any]:
    """Validate a ``compass_first_paired_live_v1`` or ``compass_first_native_only_dev_v1`` JSON report."""
    records = list(report.get("records") or [])
    native_only = bool(report.get("native_only_mode"))
    aborted = report.get("aborted_error")
    repro = report.get("reproducibility")

    cf_rows = [r for r in records if str(r.get("arm") or "") == "compass_first"]
    bu_rows = [r for r in records if str(r.get("arm") or "") == "browser_use"]

    if native_only:
        cf_audit = _audit_arm_rows(cf_rows, arm_name="compass_first", expect_model_calls=False)
        comp_reasons: list[str] = []
        val_reasons: list[str] = []
        if aborted:
            comp_reasons.append(f"run aborted: {aborted}")
        if not cf_rows:
            comp_reasons.append("no compass_first records")
        if cf_audit["duplicate_task_keys"]:
            comp_reasons.append(f"duplicate task keys: {len(cf_audit['duplicate_task_keys'])}")
        if cf_audit["blank_page_rows"]:
            val_reasons.append(f"compass_first landed on about:blank on {len(cf_audit['blank_page_rows'])} row(s)")
        if cf_audit["identical_evidence_across_sites"]:
            val_reasons.append("compass_first recorded identical evidence_sha256 across distinct sites")
        if cf_audit["invalid_run_rows"]:
            val_reasons.append(f"invalid_run rows present: {len(cf_audit['invalid_run_rows'])}")
        completed = bool(report.get("completed", True)) and not comp_reasons
        valid = not val_reasons and bool(cf_rows)
        pub_reasons = list(dict.fromkeys([*comp_reasons, *val_reasons]))
        if repro is not None and repro.get("working_tree_dirty"):
            pub_reasons.append("working tree was dirty during benchmark run")
        return {
            "completed": completed,
            "valid": valid,
            "publishable": completed and valid and not pub_reasons,
            "native_only_mode": True,
            "completion_reasons": comp_reasons,
            "validity_reasons": val_reasons,
            "publishability_reasons": pub_reasons,
            "arms": {"compass_first": {k: v for k, v in cf_audit.items() if k != "task_keys"}},
        }

    result = validate_paired_rows(
        cf_rows,
        bu_rows,
        treatment_arm="compass_first",
        baseline_arm="browser_use",
        baseline_expect_model_calls=True,
        treatment_expect_model_calls=False,
        aborted_error=aborted,
        reproducibility=repro,
    )
    if report.get("completed") is False and result["completed"]:
        result["completed"] = False
        result["completion_reasons"].append("report.completed is False")
        result["publishable"] = False
        result["publishability_reasons"].append("report.completed is False")
    return result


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


def preflight_check(
    *,
    tasks_path: Path | str | None = None,
    manifest_sha256_path: Path | str | None = None,
    outdir: Path | str | None = None,
    ledger_path: Path | str | None = None,
    cap_usd: float | None = None,
    require_api_key: bool = False,
    require_browser: bool = False,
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
                spent = float(data.get("running_total_usd") or data.get("total_usd") or 0.0)
                if cap_usd is not None and spent >= cap_usd:
                    checks["spend_ledger"] = {"ok": False, "path": str(lp), "spent_usd": spent, "cap_usd": cap_usd}
                    errors.append(f"spend ledger already at/above cap (${spent:.4f} >= ${cap_usd:.4f})")
                else:
                    checks["spend_ledger"] = {"ok": True, "path": str(lp), "spent_usd": spent, "cap_usd": cap_usd}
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

    res = PreflightResult(ok=len(errors) == 0, checks=checks, errors=errors, warnings=warnings)
    if strict and not res.ok:
        raise PreflightError("; ".join(errors))
    return res


def _cli(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print("usage: python -m benchmarks.integrity <report.json> [report2.json ...]", file=sys.stderr)
        return 2
    all_valid = True
    for raw in args:
        path = Path(raw)
        data = json.loads(path.read_text(encoding="utf-8"))
        verdict = validate_compass_first_report(data)
        print(json.dumps({"file": str(path), **verdict}, indent=2, ensure_ascii=False))
        if not verdict["valid"]:
            all_valid = False
    return 0 if all_valid else 1


if __name__ == "__main__":
    raise SystemExit(_cli())
