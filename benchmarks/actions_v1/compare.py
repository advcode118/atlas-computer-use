"""Check the preregistered bars: python benchmarks/actions_v1/compare.py <results dir glob for compass> <for browser_use>

Rows are paired by (replicate, task id). A pair is excluded only when either arm met a down site or a human check.
The bars are the ones from set 18 on. The published comparisons of sets 1 to 17 keep the bars they were run under.
"""
from __future__ import annotations

import glob
import json
import re
import statistics as st
import sys
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[2]), str(Path(__file__).resolve().parents[2] / "atlas")]
from benchmarks.actions_v1.run import grade  # noqa: E402
from benchmarks.integrity import validate_paired_rows  # noqa: E402
from compass.diagnostics import aggregate_diagnostics  # noqa: E402


def load(pattern: str) -> dict[tuple[int, str], dict]:
    out = {}
    for rep, d in enumerate(sorted(glob.glob(pattern))):
        for line in (Path(d) / "rows.jsonl").read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            r["grade"] = grade(r["answer"], r["expected"], r["status"])  # always the current, preregistered grader
            r["replicate"] = rep
            out[(rep, r["id"])] = r
    return out


def _load_latest_metadata(pattern: str) -> dict | None:
    dirs = sorted(glob.glob(pattern))
    if not dirs:
        return None
    meta_path = Path(dirs[-1]) / "metadata.json"
    if not meta_path.is_file():
        return None
    try:
        return json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


REFUSED = re.compile(r"\b(?:403|429|50[0234])\b|forbidden|access denied|cloudflare|captcha|bot check|just a moment|verification page|"
                     r"(?:security|human|browser) (?:check|verification)|(?:site|server) (?:is|was) (?:down|unavailable)", re.I)


def external(r: dict) -> bool:
    """The site was down or refused this arm, in the arm's own words. Only a run that gave no answer can count as that."""
    if r.get("failure_class") == "external" or "human check" in str(r.get("reason") or ""):
        return True
    return r.get("grade") == "unsure" and bool(REFUSED.search(f"{r.get('reason') or ''} {r.get('answer') or ''}"))


def summary(rows: list[dict]) -> dict:
    s = [r["s"] for r in rows]
    right = sum(r["grade"] == "correct" for r in rows)
    total_s = sum(s)
    total_usd = sum(r["usd"] for r in rows)
    return {
        "n": len(rows),
        "right": right,
        "wrong": sum(r["grade"] == "wrong" for r in rows),
        "unsure": sum(r["grade"] == "unsure" for r in rows),
        "mean_s": round(st.mean(s), 2) if s else 0.0,
        "median_s": round(st.median(s), 2) if s else 0.0,
        "p90_s": round(sorted(s)[int(.9 * (len(s) - 1))], 2) if s else 0.0,
        "usd": round(total_usd, 4),
        "wall_s_per_verified": round(total_s / right, 2) if right else None,
        "usd_per_verified": round(total_usd / right, 5) if right else None,
    }


def _no_model_metrics(rows: list[dict]) -> dict:
    """Distinguish coverage, precision, and overall task success for zero-model execution."""
    n = len(rows)
    zero_call = [r for r in rows if not (r.get("calls") or 0) and r.get("status") == "verified"]
    correct = sum(r["grade"] == "correct" for r in zero_call)
    wrong = sum(r["grade"] == "wrong" for r in zero_call)
    return {
        "total": n,
        "no_model_answered": len(zero_call),
        "no_model_correct": correct,
        "no_model_wrong": wrong,
        "coverage_pct": round(100.0 * len(zero_call) / n, 1) if n else 0.0,
        "precision_pct": round(100.0 * correct / len(zero_call), 1) if zero_call else None,
        "task_success_pct": round(100.0 * correct / n, 1) if n else 0.0,
    }


def main(c_glob: str, b_glob: str) -> dict:
    c, b = load(c_glob), load(b_glob)
    repro = _load_latest_metadata(c_glob)
    validity = validate_paired_rows(
        list(c.values()),
        list(b.values()),
        treatment_arm="compass",
        baseline_arm="browser_use",
        baseline_expect_model_calls=True,
        treatment_expect_model_calls=False,
        reproducibility=repro,
    )
    keys = sorted(set(c) & set(b))
    excluded = [k for k in keys if external(c[k]) or external(b[k])]
    keys = [k for k in keys if k not in excluded]
    out: dict = {
        "completed": validity["completed"],
        "valid": validity["valid"],
        "publishable": validity["publishable"],
        "validity": validity,
        "pairs": len(keys),
        "excluded": [f"r{k[0]}:{k[1]}" for k in excluded],
    }
    for name, pick in (("all", lambda r: True), ("first_visit", lambda r: r["role"] == "learn"),
                       ("repeats", lambda r: r["role"] not in ("learn", "related")),
                       ("related", lambda r: r["role"] == "related")):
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
        "1_accuracy_within_5pct": a["compass"]["right"] >= .95 * a["browser_use"]["right"],
        "2_first_visit_within_1.25x": f["compass"]["mean_s"] <= 1.25 * f["browser_use"]["mean_s"],
        "2_first_visit_cost_within_1.2x": f["compass"]["usd"] <= 1.2 * f["browser_use"]["usd"],
        "3_repeats_3x_faster": r["browser_use"]["mean_s"] >= 3 * r["compass"]["mean_s"],
        "4_repeats_3x_cheaper": r["browser_use"]["usd"] >= 3 * r["compass"]["usd"],
    }
    out["all_bars_passed"] = validity["valid"] and all(out["bars"].values())
    out["ratios"] = {"first_visit_cost": round(f["compass"]["usd"] / max(f["browser_use"]["usd"], 1e-9), 2),
                     "first_visit_speed": round(f["browser_use"]["mean_s"] / max(f["compass"]["mean_s"], 1e-9), 2),
                     "repeat_speed": round(r["browser_use"]["mean_s"] / max(r["compass"]["mean_s"], 1e-9), 2),
                     "repeat_cost": round(r["browser_use"]["usd"] / max(r["compass"]["usd"], 1e-9), 2),
                     "total_cost": round(a["browser_use"]["usd"] / max(a["compass"]["usd"], 1e-9), 2)}

    # Per-family / per-site breakdown so domain-level behaviour is never hidden by task counts.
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

    # Structured diagnostics across Compass rows.
    out["diagnostics"] = aggregate_diagnostics([c[k] for k in keys])

    # every failed replay check, and what happened next
    checks = []
    for k in keys:
        x = c[k]
        if x.get("replay_failed"):
            checks.append({"row": f"r{k[0]}:{k[1]}", "at": x["replay_failed"].get("at"), "why": x["replay_failed"].get("why"),
                           "then": x["source"], "grade": x["grade"]})
    out["replay_check_failures"] = checks
    out["compass_not_right"] = [{"row": f"r{k[0]}:{k[1]}", "grade": c[k]["grade"], "class": c[k].get("failure_class"),
                                 "failure": c[k].get("failure"), "at": c[k].get("failed_at"), "answer": c[k]["answer"],
                                 "want": c[k]["expected"]} for k in keys if c[k]["grade"] != "correct"]
    out["browser_use_not_right"] = [{"row": f"r{k[0]}:{k[1]}", "grade": b[k]["grade"], "answer": str(b[k]["answer"])[:120],
                                     "want": b[k]["expected"], "reason": str(b[k].get("reason") or "")[:120]}
                                    for k in keys if b[k]["grade"] != "correct"]
    return out


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1], sys.argv[2]), indent=1, ensure_ascii=False, default=str))
