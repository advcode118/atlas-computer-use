"""Check the preregistered bars: python benchmarks/actions_v1/compare.py <results dir glob for compass> <for browser_use>

Rows are paired by (replicate, task id). A pair is excluded only when either arm met a down site or a human check.
The bars are the ones from set 18 on. The published comparisons of sets 1 to 17 keep the bars they were run under.
"""
from __future__ import annotations

import glob
import json
import math
import re
import statistics as st
import sys
from pathlib import Path
from typing import Any

sys.path[:0] = [str(Path(__file__).resolve().parents[2]), str(Path(__file__).resolve().parents[2] / "atlas")]
from benchmarks.actions_v1.run import grade  # noqa: E402
from benchmarks.integrity import (  # noqa: E402
    nearest_rank_percentile,
    parse_nonneg_int,
    validate_paired_rows,
    verify_directory_artifact_integrity,
)
from compass.diagnostics import aggregate_diagnostics  # noqa: E402

_REP_RE = re.compile(r"(?:^|_)r(\d+)(?:_|$)", re.I)


def _replicate_of_dir(dirname: str, fallback_idx: int) -> int:
    m = _REP_RE.search(dirname)
    return int(m.group(1)) if m else fallback_idx


def _safe_nonneg_float(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        x = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(x) or x < 0.0:
        return None
    return x


def load_raw(pattern: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str], list[str], int]:
    """Load raw rows (un-mutated for validation, preserving duplicates and real replicate IDs) plus metadata.json files."""
    raw_rows: list[dict[str, Any]] = []
    meta_items: list[dict[str, Any]] = []
    meta_errors: list[str] = []
    trunc_errors: list[str] = []
    matched_dirs = sorted(glob.glob(pattern))
    for idx, d in enumerate(matched_dirs):
        dp = Path(d)
        rep = _replicate_of_dir(dp.name, idx)
        rows_path = dp / "rows.jsonl"
        dir_row_count = 0
        if rows_path.is_file():
            for line in rows_path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                r = json.loads(line)
                r["replicate"] = rep
                raw_rows.append(r)
                dir_row_count += 1
        meta_path = dp / "metadata.json"
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                if not isinstance(meta, dict):
                    meta_errors.append(f"{meta_path}: metadata root is not a JSON object")
                else:
                    meta.setdefault("label", dp.name)
                    meta_items.append(meta)
                    trunc_errors.extend(
                        verify_directory_artifact_integrity(
                            dp, rows_path=rows_path, actual_row_count=dir_row_count, meta=meta
                        )
                    )
            except Exception as exc:  # noqa: BLE001
                meta_errors.append(f"{meta_path}: {type(exc).__name__}: {exc}")
    return raw_rows, meta_items, meta_errors, trunc_errors, len(matched_dirs)


def load(pattern: str) -> dict[tuple[int, str], dict]:
    raw_rows, _, _, _, _ = load_raw(pattern)
    out: dict[tuple[int, str], dict] = {}
    for raw in raw_rows:
        if "id" in raw:
            r = dict(raw)
            r["grade"] = grade(r.get("answer"), r.get("expected", ""), r.get("status", ""))
            out[(r["replicate"], r["id"])] = r
    return out


REFUSED = re.compile(r"\b(?:403|429|50[0234])\b|forbidden|access denied|cloudflare|captcha|bot check|just a moment|verification page|"
                     r"(?:security|human|browser) (?:check|verification)|(?:site|server) (?:is|was) (?:down|unavailable)", re.I)


def external(r: dict) -> bool:
    """The site was down or refused this arm, in the arm's own words. Only a run that gave no answer can count as that."""
    if r.get("failure_class") == "external" or "human check" in str(r.get("reason") or ""):
        return True
    return r.get("grade") == "unsure" and bool(REFUSED.search(f"{r.get('reason') or ''} {r.get('answer') or ''}"))


def summary(rows: list[dict]) -> dict:
    s = [v for r in rows if (v := _safe_nonneg_float(r.get("s"))) is not None]
    usds = [v for r in rows if (v := _safe_nonneg_float(r.get("usd"))) is not None]
    right = sum(r.get("grade") == "correct" for r in rows)
    total_s = sum(s)
    total_usd = sum(usds)
    return {
        "n": len(rows),
        "right": right,
        "wrong": sum(r.get("grade") == "wrong" for r in rows),
        "unsure": sum(r.get("grade") == "unsure" for r in rows),
        "mean_s": round(st.mean(s), 2) if s else 0.0,
        "median_s": round(st.median(s), 2) if s else 0.0,
        "p90_s": round(nearest_rank_percentile(s, 0.90), 2) if s else 0.0,
        "usd": round(total_usd, 4),
        "wall_s_per_verified": round(total_s / right, 2) if right else None,
        "usd_per_verified": round(total_usd / right, 5) if right else None,
    }


def _no_model_metrics(rows: list[dict]) -> dict:
    """Distinguish coverage, precision, and overall task success for explicit zero-model execution.

    Rows with missing or malformed call counters (`parse_nonneg_int(calls) is None`) are counted under
    `unknown_calls`, NEVER truncated to 0 or treated as zero-call hits.
    """
    n = len(rows)
    unknown_calls = sum(parse_nonneg_int(r.get("calls")) is None for r in rows)
    zero_call = [
        r for r in rows
        if parse_nonneg_int(r.get("calls")) == 0 and r.get("status") == "verified"
    ]
    correct = sum(r.get("grade") == "correct" for r in zero_call)
    wrong = sum(r.get("grade") == "wrong" for r in zero_call)
    return {
        "total": n,
        "unknown_calls": unknown_calls,
        "no_model_answered": len(zero_call),
        "no_model_correct": correct,
        "no_model_wrong": wrong,
        "coverage_pct": round(100.0 * len(zero_call) / n, 1) if n else 0.0,
        "precision_pct": round(100.0 * correct / len(zero_call), 1) if zero_call else None,
        "task_success_pct": round(100.0 * correct / n, 1) if n else 0.0,
    }


def _safe_ratio(num: float, den: float) -> float | None:
    if den <= 0.0:
        return None
    return round(num / den, 2)


def main(c_glob: str, b_glob: str) -> dict:
    c_raw, c_meta, c_meta_err, c_trunc_err, c_dirs = load_raw(c_glob)
    b_raw, b_meta, b_meta_err, b_trunc_err, b_dirs = load_raw(b_glob)
    all_meta = [*c_meta, *b_meta]
    all_meta_err = [*c_meta_err, *b_meta_err]
    all_trunc_err = [*c_trunc_err, *b_trunc_err]
    total_dirs = c_dirs + b_dirs

    # Validate raw rows BEFORE synthesizing grades so missing status/timing/cost/calls/answer/expected fail closed.
    validity = validate_paired_rows(
        c_raw,
        b_raw,
        treatment_arm="compass",
        baseline_arm="browser_use",
        baseline_expect_model_calls=True,
        treatment_expect_model_calls=False,
        require_treatment_call_telemetry=True,
        required_calls_field="calls",
        require_status=True,
        require_cost=True,
        required_timing_field="s",
        require_answer_field=True,
        require_expected_field=True,
        reproducibility=all_meta if all_meta else None,
        expected_metadata_count=total_dirs if all_meta else None,
        metadata_errors=all_meta_err,
        truncation_errors=all_trunc_err,
    )

    c: dict[tuple[int, str], dict[str, Any]] = {}
    for raw in c_raw:
        if "id" in raw:
            r = dict(raw)
            r["grade"] = grade(r.get("answer"), r.get("expected", ""), r.get("status", ""))
            c[(r["replicate"], r["id"])] = r
    b: dict[tuple[int, str], dict[str, Any]] = {}
    for raw in b_raw:
        if "id" in raw:
            r = dict(raw)
            r["grade"] = grade(r.get("answer"), r.get("expected", ""), r.get("status", ""))
            b[(r["replicate"], r["id"])] = r

    keys = sorted(set(c) & set(b))
    excluded = [k for k in keys if external(c[k]) or external(b[k])]
    keys = [k for k in keys if k not in excluded]

    if not keys and validity["valid"]:
        validity["valid"] = False
        validity["publishable"] = False
        msg = "zero eligible pairs remaining after excluding external blocks"
        validity["validity_reasons"].append(msg)
        if msg not in validity["publishability_reasons"]:
            validity["publishability_reasons"].append(msg)

    out: dict = {
        "completed": validity["completed"],
        "valid": validity["valid"],
        "publishable": validity["publishable"],
        "validity": validity,
        "pairs": len(keys),
        "excluded": [f"r{k[0]}:{k[1]}" for k in excluded],
    }
    for name, pick in (("all", lambda r: True), ("first_visit", lambda r: r.get("role") == "learn"),
                       ("repeats", lambda r: r.get("role") not in ("learn", "related")),
                       ("related", lambda r: r.get("role") == "related")):
        ks = [k for k in keys if pick(c[k])]
        c_rows = [c[k] for k in ks]
        b_rows = [b[k] for k in ks]
        out[name] = {
            "compass": summary(c_rows),
            "browser_use": summary(b_rows),
            "baseline_successes_lost": sum(b[k]["grade"] == "correct" and c[k]["grade"] != "correct" for k in ks),
            "baseline_failures_recovered": sum(b[k]["grade"] != "correct" and c[k]["grade"] == "correct" for k in ks),
            "no_model_reuse": _no_model_metrics(c_rows),
        }
    a, f, r = out["all"], out["first_visit"], out["repeats"]
    out["bars"] = {
        "0_valid_run": validity["valid"],
        "1_accuracy_within_5pct": (
            a["compass"]["n"] > 0
            and a["browser_use"]["right"] > 0
            and a["compass"]["right"] >= .95 * a["browser_use"]["right"]
        ),
        "2_first_visit_within_1.25x": f["compass"]["n"] > 0 and f["browser_use"]["mean_s"] > 0 and f["compass"]["mean_s"] <= 1.25 * f["browser_use"]["mean_s"],
        "2_first_visit_cost_within_1.2x": f["compass"]["n"] > 0 and f["browser_use"]["usd"] > 0 and f["compass"]["usd"] <= 1.2 * f["browser_use"]["usd"],
        "3_repeats_3x_faster": r["compass"]["n"] > 0 and r["browser_use"]["mean_s"] > 0 and r["browser_use"]["mean_s"] >= 3 * r["compass"]["mean_s"],
        "4_repeats_3x_cheaper": r["compass"]["n"] > 0 and r["browser_use"]["usd"] > 0 and r["browser_use"]["usd"] >= 3 * r["compass"]["usd"],
    }
    out["all_bars_passed"] = validity["valid"] and len(keys) > 0 and all(out["bars"].values())
    out["ratios"] = {
        "first_visit_cost": _safe_ratio(f["compass"]["usd"], f["browser_use"]["usd"]),
        "first_visit_speed": _safe_ratio(f["browser_use"]["mean_s"], f["compass"]["mean_s"]),
        "repeat_speed": _safe_ratio(r["browser_use"]["mean_s"], r["compass"]["mean_s"]),
        "repeat_cost": _safe_ratio(r["browser_use"]["usd"], r["compass"]["usd"]),
        "total_cost": _safe_ratio(a["browser_use"]["usd"], a["compass"]["usd"]),
    }

    families: dict[str, list[tuple[int, str]]] = {}
    for k in keys:
        fam = str(c[k].get("family") or "unknown")
        families.setdefault(fam, []).append(k)
    out["per_family"] = {
        fam: {
            "compass": summary([c[k] for k in fks]),
            "browser_use": summary([b[k] for k in fks]),
            "baseline_successes_lost": sum(b[k]["grade"] == "correct" and c[k]["grade"] != "correct" for k in fks),
            "baseline_failures_recovered": sum(b[k]["grade"] != "correct" and c[k]["grade"] == "correct" for k in fks),
        }
        for fam, fks in sorted(families.items())
    }

    out["diagnostics"] = aggregate_diagnostics([c[k] for k in keys])

    checks = []
    for k in keys:
        x = c[k]
        if x.get("replay_failed"):
            checks.append({"row": f"r{k[0]}:{k[1]}", "at": x["replay_failed"].get("at"), "why": x["replay_failed"].get("why"),
                           "then": x.get("source"), "grade": x["grade"]})
    out["replay_check_failures"] = checks
    out["compass_not_right"] = [{"row": f"r{k[0]}:{k[1]}", "grade": c[k].get("grade"), "class": c[k].get("failure_class"),
                                 "failure": c[k].get("failure"), "at": c[k].get("failed_at"), "answer": c[k].get("answer"),
                                 "want": c[k].get("expected")} for k in keys if c[k].get("grade") != "correct"]
    out["browser_use_not_right"] = [{"row": f"r{k[0]}:{k[1]}", "grade": b[k]["grade"], "answer": str(b[k].get("answer"))[:120],
                                     "want": b[k].get("expected"), "reason": str(b[k].get("reason") or "")[:120]}
                                    for k in keys if b[k]["grade"] != "correct"]
    return out


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1], sys.argv[2]), indent=1, ensure_ascii=False, default=str))
