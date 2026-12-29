"""Print today's number for every measure in docs/GOALS.md, from the stored benchmark rows. Free: no model, no browser.

python tools/goals.py [--json]
"""
from __future__ import annotations

import argparse
import json
import math
import re
import statistics as st
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "web")]
from benchmarks.integrity import (  # noqa: E402
    is_external_block,
    nearest_rank_percentile,
    parse_nonneg_int,
    validate_paired_rows,
    verify_directory_artifact_integrity,
)
from build import HARD, SINCE, set_no, sums, task_pairs  # noqa: E402  the pooling the website uses, marks read by hand included

# Documented preregistered one-sided cap-stop sets: (arm_with_extra_rows, max_extra_rows).
# Raw rows are still audited in full; unmatched rows on the wrong side, on both sides, or exceeding the bound fail validity.
PREREGISTERED_CAP_STOPS: dict[str, tuple[str, int]] = {
    "blind24": ("compass", 18),
    "blind27": ("browser_use", 4),
}
_BLIND_SET_RE = re.compile(r"^(blind\d+)_")


def _p90(vals: list[float]) -> float:
    return round(nearest_rank_percentile(vals, 0.90), 2) if vals else 0.0


def _safe_div(num: float, den: float) -> float | None:
    if den <= 0.0:
        return None
    return num / den


def _safe_float(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        x = float(val)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) and x >= 0.0 else None


def _is_explicit_zero_call_verified(row: dict[str, Any]) -> bool:
    return parse_nonneg_int(row.get("calls")) == 0 and row.get("status") == "verified"


def _pair_metrics(pairs: list[tuple[dict, dict]]) -> dict[str, Any]:
    if not pairs:
        return {"n": 0}
    c_times = [v for p in pairs if (v := _safe_float(p[0].get("s"))) is not None]
    b_times = [v for p in pairs if (v := _safe_float(p[1].get("s"))) is not None]
    c_usds = [v for p in pairs if (v := _safe_float(p[0].get("usd"))) is not None]
    b_usds = [v for p in pairs if (v := _safe_float(p[1].get("usd"))) is not None]
    c_ok = sum(p[0].get("grade") == "correct" for p in pairs)
    b_ok = sum(p[1].get("grade") == "correct" for p in pairs)
    c_bad = sum(p[0].get("grade") == "wrong" for p in pairs)
    b_bad = sum(p[1].get("grade") == "wrong" for p in pairs)
    c_s = st.mean(c_times) if c_times else 0.0
    b_s = st.mean(b_times) if b_times else 0.0
    c_tot_s = sum(c_times)
    b_tot_s = sum(b_times)
    c_tot_usd = sum(c_usds)
    b_tot_usd = sum(b_usds)
    c_usd_100 = 100.0 * st.mean(c_usds) if c_usds else 0.0
    b_usd_100 = 100.0 * st.mean(b_usds) if b_usds else 0.0
    lost = sum(p[1].get("grade") == "correct" and p[0].get("grade") != "correct" for p in pairs)
    recovered = sum(p[1].get("grade") != "correct" and p[0].get("grade") == "correct" for p in pairs)
    unknown_calls = sum(parse_nonneg_int(p[0].get("calls")) is None for p in pairs)
    no_model = [p for p in pairs if _is_explicit_zero_call_verified(p[0])]
    no_model_right = sum(p[0].get("grade") == "correct" for p in no_model)
    n = len(pairs)
    speed = _safe_div(b_s, c_s)
    cost = _safe_div(b_usd_100, c_usd_100)
    return {
        "n": n,
        "compass_right": c_ok,
        "browser_use_right": b_ok,
        "relative_accuracy_pct": round(100.0 * c_ok / b_ok, 1) if b_ok else None,
        "compass_wrong": c_bad,
        "browser_use_wrong": b_bad,
        "compass_mean_s": round(c_s, 2),
        "browser_use_mean_s": round(b_s, 2),
        "compass_median_s": round(st.median(c_times), 2) if c_times else 0.0,
        "browser_use_median_s": round(st.median(b_times), 2) if b_times else 0.0,
        "compass_p90_s": _p90(c_times),
        "browser_use_p90_s": _p90(b_times),
        "speed_ratio": round(speed, 2) if speed is not None else None,
        "cost_ratio": round(cost, 2) if cost is not None else None,
        "compass_wall_s_per_verified": round(c_tot_s / c_ok, 2) if c_ok else None,
        "browser_use_wall_s_per_verified": round(b_tot_s / b_ok, 2) if b_ok else None,
        "compass_usd_per_verified": round(c_tot_usd / c_ok, 5) if c_ok else None,
        "browser_use_usd_per_verified": round(b_tot_usd / b_ok, 5) if b_ok else None,
        "baseline_successes_lost": lost,
        "baseline_failures_recovered": recovered,
        "unknown_calls": unknown_calls,
        "no_model_coverage_pct": round(100.0 * len(no_model) / n, 1) if n else 0.0,
        "no_model_precision_pct": round(100.0 * no_model_right / len(no_model), 1) if no_model else None,
        "no_model_task_success_pct": round(100.0 * no_model_right / n, 1) if n else 0.0,
    }


def line(name: str, pairs: list) -> str:
    """Browser Use over Compass for time and cost, so higher is better for Compass."""
    if not pairs:
        return f"{name:<34} none"
    x = sums(pairs)
    (c_ok, b_ok), (c_bad, b_bad), (c_s, b_s), (c_usd, b_usd) = x["right"], x["wrong"], x["s"], x["usd"]
    acc_str = f"{c_ok / b_ok:.1%}" if b_ok else "n/a"
    spd_str = f"{b_s / c_s:.2f}x faster" if c_s > 0 else "n/a"
    cst_str = f"{b_usd / c_usd:.2f}x cheaper" if c_usd > 0 else "n/a"
    return (f"{name:<34} n={x['n']:<4} right {c_ok}/{b_ok} ({acc_str})  wrong {c_bad}/{b_bad}  "
            f"{c_s:.1f}s/{b_s:.1f}s = {spd_str}  {cst_str}")


def _read_dir_metadata(
    d: Path,
    rows_path: Path,
    dir_row_count: int,
    meta_items: list[dict[str, Any]],
    meta_errors: list[str],
    trunc_errors: list[str],
) -> None:
    meta_path = d / "metadata.json"
    if not meta_path.is_file():
        return
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if not isinstance(meta, dict):
            meta_errors.append(f"{meta_path}: metadata root is not a JSON object")
        else:
            meta.setdefault("label", d.name)
            meta_items.append(meta)
            trunc_errors.extend(
                verify_directory_artifact_integrity(
                    d, rows_path=rows_path, actual_row_count=dir_row_count, meta=meta
                )
            )
    except Exception as exc:  # noqa: BLE001
        meta_errors.append(f"{meta_path}: {type(exc).__name__}: {exc}")


def _raw_agent_sets() -> dict[str, dict[str, Any]]:
    """Load raw un-deduplicated agent_v1 rows and metadata.json per blind set (preserves duplicates)."""
    res_dir = ROOT / "benchmarks" / "agent_v1" / "results"
    sets: dict[str, dict[str, Any]] = {}
    if not res_dir.is_dir():
        return sets
    for d in sorted(res_dir.iterdir()):
        if not d.is_dir():
            continue
        m = _BLIND_SET_RE.match(d.name)
        if not m:
            continue
        name = m.group(1)
        is_compass = "_compass_" in d.name
        is_pw = "_playwright_" in d.name
        if not is_compass and not is_pw:
            continue
        rows_path = d / "rows.jsonl"
        if not rows_path.is_file():
            continue
        bucket = sets.setdefault(
            name, {"compass": [], "playwright": [], "meta": [], "meta_errors": [], "trunc_errors": [], "dir_count": 0}
        )
        bucket["dir_count"] += 1
        target = bucket["compass"] if is_compass else bucket["playwright"]
        dir_count = 0
        for raw in rows_path.read_text(encoding="utf-8").splitlines():
            if not raw.strip():
                continue
            target.append(json.loads(raw))
            dir_count += 1
        _read_dir_metadata(d, rows_path, dir_count, bucket["meta"], bucket["meta_errors"], bucket["trunc_errors"])
    return sets


def agent_rows(kind: str) -> dict[tuple[str, str], dict]:
    """Keyed view over stored agent_v1 rows (used after raw validation)."""
    rows = {}
    for name, bucket in _raw_agent_sets().items():
        for r in bucket.get(kind, []):
            if "id" in r:
                rows[name, r["id"]] = r
    return rows


def _raw_actions_sets() -> dict[str, dict[str, Any]]:
    """Load raw un-intersected rows + metadata.json for every blind set >= SINCE, including single-arm sets (e.g. blind22)."""
    res_dir = ROOT / "benchmarks" / "actions_v1" / "results"
    sets: dict[str, dict[str, Any]] = {}
    if not res_dir.is_dir():
        return sets
    for d in sorted(res_dir.iterdir()):
        if not d.is_dir():
            continue
        m = _BLIND_SET_RE.match(d.name)
        if not m:
            continue
        name = m.group(1)
        if set_no(name) < SINCE:
            continue
        rows_path = d / "rows.jsonl"
        if not rows_path.is_file():
            continue
        is_compass = "_compass_" in d.name
        is_bu = "_browser_use_" in d.name
        if not is_compass and not is_bu:
            continue
        bucket = sets.setdefault(
            name, {"compass": [], "browser_use": [], "meta": [], "meta_errors": [], "trunc_errors": [], "dir_count": 0}
        )
        bucket["dir_count"] += 1
        rep_m = re.search(r"_r(\d+)_", d.name)
        rep = int(rep_m.group(1)) if rep_m else 0
        target = bucket["compass"] if is_compass else bucket["browser_use"]
        dir_count = 0
        for raw in rows_path.read_text(encoding="utf-8").splitlines():
            if not raw.strip():
                continue
            r = json.loads(raw)
            r.setdefault("replicate", rep)
            target.append(r)
            dir_count += 1
        _read_dir_metadata(d, rows_path, dir_count, bucket["meta"], bucket["meta_errors"], bucket["trunc_errors"])
    return sets


def _pairs_from_raw_actions(
    raw_dirs: dict[str, dict[str, Any]],
) -> tuple[dict[tuple[str, str, str], tuple[dict[str, Any], dict[str, Any]]], dict[str, list[str]]]:
    """Build paired actions_v1 rows directly from raw directories + read_by_hand.json without crashing on missing rows."""
    runs: dict[tuple[str, str, str], dict[str, dict[str, Any]]] = {}
    for name, bucket in raw_dirs.items():
        for arm in ("compass", "browser_use"):
            for r in bucket.get(arm, []):
                if "id" not in r:
                    continue
                rep = f"r{r.get('replicate', 1)}"
                runs.setdefault((name, rep, str(r["id"])), {})[arm] = dict(r)

    missing_manual: dict[str, list[str]] = {}
    hand_path = ROOT / "benchmarks" / "actions_v1" / "results" / "read_by_hand.json"
    if hand_path.is_file():
        for x in json.loads(hand_path.read_text(encoding="utf-8")):
            sname = str(x["set"])
            if sname not in raw_dirs:
                continue
            key = (sname, "r1", str(x["id"]))
            arm = str(x["arm"])
            if key not in runs or arm not in runs[key]:
                missing_manual.setdefault(sname, []).append(f"read_by_hand entry missing: {sname}/{x['id']} ({arm})")
                continue
            runs[key][arm].update(grade=x.get("grade", "correct"), by_hand=True)

    pairs = {k: (p["compass"], p["browser_use"]) for k, p in runs.items() if "compass" in p and "browser_use" in p}
    return pairs, missing_manual


def collect_scoreboard() -> dict[str, Any]:
    raw_dirs = _raw_actions_sets()
    missing_manual_by_set: dict[str, list[str]] = {}
    if raw_dirs:
        raw_found, missing_manual_by_set = _pairs_from_raw_actions(raw_dirs)
    else:
        raw_found = {k: p for k, p in task_pairs().items() if k[0].startswith("blind") and set_no(k[0]) >= SINCE}

    all_set_names = sorted({*(k[0] for k in raw_found), *raw_dirs.keys()}, key=set_no)

    set_validity: dict[str, dict[str, Any]] = {}
    valid_sets: set[str] = set()
    invalid_sets: dict[str, list[str]] = {}
    partial_sets: dict[str, dict[str, Any]] = {}

    for name in all_set_names:
        in_found = any(k[0] == name for k in raw_found)
        if name in raw_dirs:
            bucket = raw_dirs[name]
            c_rows, b_rows = bucket["compass"], bucket["browser_use"]
            meta_items = bucket["meta"]
            meta_errors = bucket["meta_errors"]
            trunc_errors = [*bucket.get("trunc_errors", []), *missing_manual_by_set.get(name, [])]
            dir_count = bucket["dir_count"]
            cap_spec = PREREGISTERED_CAP_STOPS.get(name)
        else:
            c_rows = [p[0] for k, p in raw_found.items() if k[0] == name]
            b_rows = [p[1] for k, p in raw_found.items() if k[0] == name]
            meta_items, meta_errors, trunc_errors, dir_count = [], [], [], 0
            cap_spec = None

        v = validate_paired_rows(
            c_rows,
            b_rows,
            treatment_arm="compass",
            baseline_arm="browser_use",
            baseline_expect_model_calls=True,
            treatment_expect_model_calls=False,
            require_treatment_call_telemetry=True,
            required_calls_field="calls",
            require_status=True,
            require_cost=True,
            required_timing_field="s",
            require_grade=True,
            require_answer_field=True,
            reproducibility=meta_items if meta_items else None,
            expected_metadata_count=dir_count if meta_items else None,
            metadata_errors=meta_errors,
            truncation_errors=trunc_errors,
            allowed_one_sided_cap_stop=cap_spec,
        )
        only_c = v["task_identity_check"]["only_in_compass"]
        only_b = v["task_identity_check"]["only_in_browser_use"]
        raw_completed = not only_c and not only_b and not trunc_errors and bool(c_rows) and bool(b_rows)

        entry: dict[str, Any] = {
            "completed": v["completed"],
            "valid": v["valid"],
            "publishable": v["publishable"],
            "cap_stop_partial": bool(cap_spec is not None and not raw_completed and v["valid"]),
            "validity_reasons": v["validity_reasons"],
            "publishability_reasons": v["publishability_reasons"],
            "raw_completed": raw_completed,
            "raw_compass_rows": len(c_rows),
            "raw_browser_use_rows": len(b_rows),
            "raw_only_in_compass": only_c,
            "raw_only_in_browser_use": only_b,
            "eligible_pairs": v["eligible_pairs"],
            "excluded_external_pairs": v["excluded_pairs"],
            "infrastructure_failures": {
                "compass": v["arms"]["compass"]["infrastructure_failures"],
                "browser_use": v["arms"]["browser_use"]["infrastructure_failures"],
            },
        }
        set_validity[name] = entry
        if not raw_completed and v["valid"]:
            partial_sets[name] = {
                "only_in_compass": len(only_c),
                "only_in_browser_use": len(only_b),
                "cap_stop": cap_spec is not None,
            }
        if v["valid"] and in_found:
            valid_sets.add(name)
        elif not v["valid"]:
            invalid_sets[name] = v["validity_reasons"] or v["completion_reasons"]

    found = {k: p for k, p in raw_found.items() if k[0] in valid_sets}
    pairs = [*found.values()]
    again = [p for p in pairs if p[0].get("role") != "learn"]
    first = [p for p in pairs if p[0].get("role") == "learn"]
    hard = [p for p in again if HARD.match(str(p[0].get("id") or ""))]
    newest = max(valid_sets, key=set_no) if valid_sets else ""

    elig_found = {k: p for k, p in found.items() if not (is_external_block(p[0]) or is_external_block(p[1]))}
    elig_pairs = [*elig_found.values()]
    elig_again = [p for p in elig_pairs if p[0].get("role") != "learn"]
    elig_first = [p for p in elig_pairs if p[0].get("role") == "learn"]
    elig_hard = [p for p in elig_again if HARD.match(str(p[0].get("id") or ""))]
    excluded_external_pairs = len(pairs) - len(elig_pairs)

    per_set = {}
    for name in sorted(valid_sets, key=set_no):
        mine = [p for k, p in found.items() if k[0] == name and p[0].get("role") != "learn"]
        mine_elig = [p for k, p in elig_found.items() if k[0] == name and p[0].get("role") != "learn"]
        m = _pair_metrics(mine)
        m["registered_eligible_n"] = len(mine_elig)
        per_set[name] = m

    # Validate G6 (agent_v1: Compass MCP vs Playwright MCP) on RAW un-deduplicated rows for BOTH arms.
    raw_agent = _raw_agent_sets()
    agent_set_names = sorted(raw_agent.keys())
    agent_validity: dict[str, dict[str, Any]] = {}
    valid_agent_sets: set[str] = set()
    invalid_agent_sets: dict[str, list[str]] = {}
    agent_infra_warnings: dict[str, dict[str, int]] = {}

    for name in agent_set_names:
        bucket = raw_agent[name]
        c_list, w_list = bucket["compass"], bucket["playwright"]
        meta_items = bucket["meta"]
        meta_errors = bucket["meta_errors"]
        trunc_errors = bucket.get("trunc_errors", [])
        dir_count = bucket["dir_count"]
        av = validate_paired_rows(
            c_list,
            w_list,
            treatment_arm="compass",
            baseline_arm="playwright",
            treatment_expect_model_calls=True,
            baseline_expect_model_calls=True,
            require_treatment_call_telemetry=True,
            required_calls_field="turns",
            require_cost=True,
            required_timing_field="s",
            require_grade=True,
            require_answer_field=True,
            reproducibility=meta_items if meta_items else None,
            expected_metadata_count=dir_count if meta_items else None,
            metadata_errors=meta_errors,
            truncation_errors=trunc_errors,
        )
        c_infra = av["arms"]["compass"]["infrastructure_failures"]
        w_infra = av["arms"]["playwright"]["infrastructure_failures"]
        agent_validity[name] = {
            "completed": av["completed"],
            "valid": av["valid"],
            "publishable": av["publishable"],
            "validity_reasons": av["validity_reasons"],
            "publishability_reasons": av["publishability_reasons"],
            "infrastructure_failures": {"compass": c_infra, "playwright": w_infra},
        }
        if c_infra or w_infra:
            agent_infra_warnings[name] = {"compass": c_infra, "playwright": w_infra}
        if av["valid"]:
            valid_agent_sets.add(name)
        else:
            invalid_agent_sets[name] = av["validity_reasons"] or av["completion_reasons"]

    c_agent = {(name, r["id"]): r for name in valid_agent_sets for r in raw_agent[name]["compass"] if "id" in r}
    w_agent = {(name, r["id"]): r for name in valid_agent_sets for r in raw_agent[name]["playwright"] if "id" in r}

    agent_sets: dict[str, Any] = {}
    for name in [*sorted(valid_agent_sets), "all"]:
        keys = [
            k for k in c_agent
            if k in w_agent and (name == "all" or k[0] == name)
        ]
        if not keys:
            continue
        right = [sum(arm[k].get("grade") == "correct" for k in keys) for arm in (c_agent, w_agent)]
        rep = [k for k in keys if c_agent[k].get("role") != "learn"]
        if rep:
            cost_means = [st.mean(_safe_float(arm[k].get("usd")) for k in rep) for arm in (c_agent, w_agent)]
            sec_means = [st.mean(_safe_float(arm[k].get("s")) for k in rep) for arm in (c_agent, w_agent)]
            cost_ratio = _safe_div(cost_means[0], cost_means[1])
            time_ratio = _safe_div(sec_means[0], sec_means[1])
        else:
            cost_ratio, time_ratio = None, None
        agent_sets[name] = {
            "n": len(keys),
            "compass_right": right[0],
            "playwright_right": right[1],
            "repeat_cost_ratio": round(cost_ratio, 2) if cost_ratio is not None else None,
            "repeat_time_ratio": round(time_ratio, 2) if time_ratio is not None else None,
        }

    return {
        "since_set": SINCE,
        "valid_set_count": len(valid_sets),
        "total_set_count": len(all_set_names),
        "invalid_sets_excluded": invalid_sets,
        "partial_sets_warning": partial_sets,
        "set_validity": set_validity,
        "newest_set": newest,
        "all": _pair_metrics(pairs),
        "repeats": _pair_metrics(again),
        "hard_repeats": _pair_metrics(hard),
        "first_visits": _pair_metrics(first),
        "excluded_external_pairs": excluded_external_pairs,
        "registered_eligible_all": _pair_metrics(elig_pairs),
        "registered_eligible_repeats": _pair_metrics(elig_again),
        "registered_eligible_hard_repeats": _pair_metrics(elig_hard),
        "registered_eligible_first_visits": _pair_metrics(elig_first),
        "per_set_repeats": per_set,
        "agent_mcp": agent_sets,
        "agent_valid_set_count": len(valid_agent_sets),
        "agent_invalid_sets_excluded": invalid_agent_sets,
        "agent_infra_warnings": agent_infra_warnings,
        "agent_validity": agent_validity,
        "_pairs": pairs,
        "_again": again,
        "_first": first,
        "_hard": hard,
        "_found": found,
        "_elig_pairs": elig_pairs,
    }


def _fmt_opt(val: float | None, fmt: str) -> str:
    return fmt.format(val) if val is not None else "n/a"


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Print Compass canonical scoreboard from stored benchmark results.")
    ap.add_argument("--json", action="store_true", help="Print machine-readable JSON scoreboard.")
    args = ap.parse_args(argv)

    board = collect_scoreboard()
    if args.json:
        public = {k: v for k, v in board.items() if not k.startswith("_")}
        print(json.dumps(public, indent=2, ensure_ascii=False))
        return

    found = board["_found"]
    pairs = board["_pairs"]
    again = board["_again"]
    newest = board["newest_set"]
    free = [p for p in again if _is_explicit_zero_call_verified(p[0])]

    print(
        f"Tasks, Compass/Browser Use, blind sets from {SINCE} on "
        f"({board['valid_set_count']} valid sets; {len(board['invalid_sets_excluded'])} invalid excluded)"
    )
    if board["invalid_sets_excluded"]:
        inv = ", ".join(f"{k} ({'; '.join(v[:1])})" for k, v in sorted(board["invalid_sets_excluded"].items()))
        print(f"Excluded invalid sets: {inv}")
    if board["partial_sets_warning"]:
        parts = ", ".join(
            f"{k} (cap_stop={v['cap_stop']}, only_compass={v['only_in_compass']}, only_bu={v['only_in_browser_use']})"
            for k, v in sorted(board["partial_sets_warning"].items())
        )
        print(f"Raw parity warning (unmatched rows): {parts}")

    if not pairs:
        print("No valid paired blind sets available.")
    else:
        print(line("G1 all (inclusive pool)", pairs))
        print(line("G1 registered eligible", board["_elig_pairs"]) + f"  (excl. {board['excluded_external_pairs']} external blocks)")
        print(line("G2 G3 repeats", again))
        print(line("G2 G3 hard repeats", board["_hard"]))
        print(line("G4 first visits", board["_first"]))
        g5_pct = f"{len(free) / len(again):.0%}" if again else "n/a"
        print(f"{'G5 repeats without the model':<34} {len(free)}/{len(again)} = {g5_pct}")

        all_m = board["all"]
        elig_m = board["registered_eligible_all"]
        rep_m = board["repeats"]
        print(
            f"{'Scoreboard (inclusive)':<34} "
            f"wall/ok {_fmt_opt(all_m.get('compass_wall_s_per_verified'), '{}s')}/"
            f"{_fmt_opt(all_m.get('browser_use_wall_s_per_verified'), '{}s')}  "
            f"$/ok {_fmt_opt(all_m.get('compass_usd_per_verified'), '${:.4f}')}/"
            f"{_fmt_opt(all_m.get('browser_use_usd_per_verified'), '${:.4f}')}  "
            f"p90 {all_m.get('compass_p90_s', 0.0)}s/{all_m.get('browser_use_p90_s', 0.0)}s  "
            f"lost {all_m.get('baseline_successes_lost', 0)}  recovered {all_m.get('baseline_failures_recovered', 0)}"
        )
        if elig_m.get("n"):
            print(
                f"{'Scoreboard (registered eligible)':<34} "
                f"wall/ok {_fmt_opt(elig_m.get('compass_wall_s_per_verified'), '{}s')}/"
                f"{_fmt_opt(elig_m.get('browser_use_wall_s_per_verified'), '{}s')}  "
                f"$/ok {_fmt_opt(elig_m.get('compass_usd_per_verified'), '${:.4f}')}/"
                f"{_fmt_opt(elig_m.get('browser_use_usd_per_verified'), '${:.4f}')}  "
                f"p90 {elig_m.get('compass_p90_s', 0.0)}s/{elig_m.get('browser_use_p90_s', 0.0)}s  "
                f"lost {elig_m.get('baseline_successes_lost', 0)}  recovered {elig_m.get('baseline_failures_recovered', 0)}"
            )
        if rep_m.get("n"):
            print(
                f"{'Repeats no-model coverage/prec':<34} "
                f"coverage {rep_m['no_model_coverage_pct']:.1f}%  "
                f"precision {_fmt_opt(rep_m.get('no_model_precision_pct'), '{:.1f}%')}  "
                f"task_success {rep_m['no_model_task_success_pct']:.1f}%"
            )

        print("Repeats, set by set (the pool can hide a trend)")
        for name in sorted({k[0] for k in found}, key=set_no):
            mine = [p for k, p in found.items() if k[0] == name and p[0]["role"] != "learn"]
            print("  " + line(name + (" (newest)" if name == newest else ""), mine)
                  + f"  no model {sum(_is_explicit_zero_call_verified(p[0]) for p in mine)}/{len(mine)}")

    print(
        f"Agent with Compass / with Playwright MCP "
        f"({board['agent_valid_set_count']} valid sets; {len(board['agent_invalid_sets_excluded'])} invalid excluded)"
    )
    if board["agent_infra_warnings"]:
        warn = ", ".join(
            f"{k} (compass={v['compass']}, playwright={v['playwright']})"
            for k, v in sorted(board["agent_infra_warnings"].items())
        )
        print(f"  Agent infra warnings: {warn}")
    if board["agent_invalid_sets_excluded"]:
        inv_a = ", ".join(f"{k} ({'; '.join(v[:1])})" for k, v in sorted(board["agent_invalid_sets_excluded"].items()))
        print(f"  Excluded invalid agent sets: {inv_a}")
    for name, m in board["agent_mcp"].items():
        c_str = _fmt_opt(m.get("repeat_cost_ratio"), "{:.2f}x")
        t_str = _fmt_opt(m.get("repeat_time_ratio"), "{:.2f}x")
        print(f"  {'G6 ' + name:<32} n={m['n']:<4} right {m['compass_right']}/{m['playwright_right']}  repeats {c_str} the cost, {t_str} the time")


if __name__ == "__main__":
    main()
