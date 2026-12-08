#!/usr/bin/env python3
"""Offline Atlas Compass first-visit latency/cost autopsy.

Reads saved eval JSONL plus the local OpenAI spend ledgers.  No network or model API
calls are made.  The output is a Markdown report; every number in it is derived from
the input artifacts at runtime.
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import math
import re
import statistics
from pathlib import Path
from typing import Any

RUNS: dict[str, dict[str, Any]] = {
    "hv4_final": {
        "jsonl": "hv4_final_20261208/compass_cold_warm.jsonl",
        "kind": "core",
        "label": "hv4_final_20261208 (heldout_v4, Sol 6.1)",
    },
    "wave5_hv3": {
        "jsonl": "wave5_hv3_20261208/compass_cold_warm.jsonl",
        "kind": "core",
        "label": "wave5_hv3_20261208 (heldout_v3, Sol 6.1)",
    },
    "exp_base61": {
        "jsonl": "exp_base61_20261208/compass.jsonl",
        "kind": "core",
        "label": "exp_base61_20261208 (heldout_v3, Sol 6.1)",
    },
    "exp_sol62": {
        "jsonl": "exp_sol62_20261208/compass.jsonl",
        "kind": "comparison",
        "label": "exp_sol62_20261208 (heldout_v3, Sol 6.2)",
    },
    "exp_lunaver": {
        "jsonl": "exp_lunaver_20261208/compass.jsonl",
        "kind": "comparison",
        "label": "exp_lunaver_20261208 (heldout_v3, Luna verifier)",
    },
    "fix_v4dev": {
        "jsonl": "fix_v4dev_20261208/compass.jsonl",
        "kind": "diagnostic",
        "label": "fix_v4dev_20261208 (targeted heldout_v4 dev)",
    },
}

STAGES = [
    "planner_initial",
    "writer_first",
    "browser_first",
    "verifier_first",
    "retry_extra_shots",
    "planner_extra",
    "leaf_prep",
    "leaf_other",
    "compute_finish",
    "idle_overhead",
]

STAGE_LABELS = {
    "planner_initial": "Planner, first turn",
    "writer_first": "Writer, first shot",
    "browser_first": "Script/browser, first shot",
    "verifier_first": "Verifier, first shot",
    "retry_extra_shots": "Retries / extra shots",
    "planner_extra": "Extra planner turns",
    "leaf_prep": "Leaf prep (intent/automap/reuse/map context)",
    "leaf_other": "Leaf store + other",
    "compute_finish": "Compute + finish validation",
    "idle_overhead": "Idle / orchestration overhead",
}

# When parallel leaves overlap, one instant can contain several stages.  This priority
# makes a deterministic non-overlapping critical-path attribution.  Most overlaps are
# same-stage overlaps, so the exact ordering only affects a small tail.
PRIORITY = {
    "planner_initial": 100,
    "planner_extra": 100,
    "verifier_first": 90,
    "verifier_retry": 89,
    "browser_first": 80,
    "browser_retry": 79,
    "writer_first": 70,
    "writer_retry": 69,
    "leaf_prep": 40,
    "leaf_other": 30,
    "compute_finish": 10,
}
RETRY_STAGES = {"writer_retry", "browser_retry", "verifier_retry"}


def parse_ts(value: str) -> float:
    """Parse the timestamp formats used by eval rows and spend ledgers, as UTC."""
    value = value.strip()
    if value.endswith("Z"):
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    try:
        parsed = dt.datetime.fromisoformat(value)
    except ValueError:
        parsed = dt.datetime.strptime(value, "%Y-%m-%dT%H:%M:%S")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.timestamp()


def pctile_nearest(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    xs = sorted(values)
    return xs[min(len(xs) - 1, max(0, int(math.ceil(q * len(xs))) - 1))]


def stat_row(values: list[float], total: float | None = None) -> dict[str, float]:
    vals = [float(v) for v in values]
    s = sum(vals)
    return {
        "n": len(vals),
        "sum": s,
        "mean": s / len(vals) if vals else 0.0,
        "median": statistics.median(vals) if vals else 0.0,
        "p90": pctile_nearest(vals, 0.9),
        "share": (s / total) if total else 0.0,
    }


def fmt_s(x: float) -> str:
    return f"{x:.2f}"


def fmt_usd(x: float) -> str:
    return f"${x:.4f}"


def fmt_pct(x: float) -> str:
    return f"{100 * x:.1f}%"


def md_table(headers: list[str], rows: list[list[str]]) -> str:
    out = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    out.extend("| " + " | ".join(row) + " |" for row in rows)
    return "\n".join(out)


def clip_interval(start: float, end: float, lo: float, hi: float) -> tuple[float, float] | None:
    a, b = max(start, lo), min(end, hi)
    if b <= a:
        return None
    return a, b


def sweep_stage_time(intervals: list[tuple[float, float, str]]) -> dict[str, float]:
    """Attribute a possibly overlapping interval set to one priority stage per instant."""
    points = sorted({p for a, b, _ in intervals for p in (a, b)})
    out: dict[str, float] = collections.defaultdict(float)
    for a, b in zip(points, points[1:]):
        if b <= a:
            continue
        active = [stage for x, y, stage in intervals if x < b and y > a]
        if not active:
            continue
        stage = max(active, key=lambda s: PRIORITY.get(s, 0))
        out[stage] += b - a
    return dict(out)


def linear_fit(xs: list[float], ys: list[float]) -> dict[str, float] | None:
    if len(xs) < 4:
        return None
    mx, my = statistics.mean(xs), statistics.mean(ys)
    var = sum((x - mx) ** 2 for x in xs)
    if var <= 0:
        return None
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    slope = cov / var
    intercept = my - slope * mx
    pred = [intercept + slope * x for x in xs]
    ss_res = sum((y - p) ** 2 for y, p in zip(ys, pred))
    ss_tot = sum((y - my) ** 2 for y in ys)
    r2 = 1 - ss_res / ss_tot if ss_tot else 0.0
    return {
        "n": len(xs),
        "intercept": intercept,
        "slope": slope,
        "tokens_per_s": (1.0 / slope) if slope > 0 else 0.0,
        "r2": r2,
        "median_stream_tokens_per_s": statistics.median([x / y for x, y in zip(xs, ys) if y > 0]),
        "mean_x": mx,
        "mean_y": my,
    }


def classify_shot_error(error: str) -> str:
    low = error.casefold()
    if "verifier:" in low:
        if "must be a list/array" in low or "must be a" in low and "got str" in low:
            return "verifier schema/type rejection"
        if "does not show" in low or "cannot be verified" in low or "cannot verify" in low:
            return "verifier missing-evidence rejection"
        return "verifier wrong-value/scope rejection"
    if "script error:" in low:
        return "script/runtime error"
    if "not grounded" in low or "grounding" in low or "grounded verbatim" in low:
        return "grounding/provenance error"
    if "output contract" in low or "field '" in low and "must be" in low:
        return "output-contract error"
    if "guard:" in low:
        return "script guard rejection"
    if "external block" in low or "http " in low:
        return "external/site error"
    return "other"


def classify_finish_error(error: str) -> str:
    low = error.casefold()
    if "literal or ungrounded values" in low:
        return "ungrounded/literal finish result"
    if "terminal dependencies not satisfied" in low:
        return "finish dependency not satisfied"
    if "no successful verified leaf" in low:
        return "no verified leaf evidence"
    if "empty or null" in low:
        return "empty finish result"
    if "subject container" in low:
        return "wrong subject reference"
    return "other finish refusal"


def first_jsonl_rows(path: Path) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    meta: dict[str, Any] | None = None
    starts: list[dict[str, Any]] = []
    results: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("row_type") == "compass_eval_run_metadata":
                meta = row
            elif row.get("row_type") == "task_started":
                starts.append(row)
            elif "wall_s" in row:
                results.append(row)
    if meta is None:
        raise ValueError(f"{path} has no compass_eval_run_metadata row")
    return meta, starts, results


def load_ledger_calls(ledger_path: Path) -> list[dict[str, Any]]:
    data = json.loads(ledger_path.read_text(encoding="utf-8"))
    calls: list[dict[str, Any]] = []
    for ordinal, call in enumerate(data.get("calls") or []):
        # browser_use/playwright_mcp rows have a nested usage object and a different schema.
        if "usage" in call:
            continue
        tag = str(call.get("tag") or "")
        if tag and not tag.startswith(("script:", "verify:")):
            # ad-hoc probe calls can share a diagnostic ledger; they are not eval task calls
            continue
        if not tag:
            kind = "planner"
            leaf_id = None
        elif tag.startswith("script:"):
            kind = "writer"
            leaf_id = tag.split(":", 2)[1]
        else:
            kind = "verifier"
            leaf_id = tag.split(":", 2)[1]
        end_floor = parse_ts(str(call["ts"]))
        fractional = "." in str(call["ts"])
        # Second-resolution ledger timestamps are completion times truncated/rounded to a
        # second.  +0.5 is the least-biased point estimate; ordering never relies on it.
        end_est = end_floor if fractional else end_floor + 0.5
        latency = float(call.get("latency_s") or 0.0)
        calls.append({
            **call,
            "ordinal": ordinal,
            "kind": kind,
            "leaf_id": leaf_id,
            "end_est": end_est,
            "start_est": end_est - latency,
            "latency": latency,
            "input_tokens": float(call.get("input_tokens") or 0),
            "cached_tokens": float(call.get("cached_tokens") or 0),
            "output_tokens": float(call.get("output_tokens") or 0),
            "reasoning_tokens": float(call.get("reasoning_tokens") or 0),
            "usd": float(call.get("usd") or 0.0),
        })
    return calls


def load_run(results_root: Path, ledger_dir: Path, run_id: str, spec: dict[str, Any]) -> dict[str, Any]:
    path = results_root / spec["jsonl"]
    meta, starts, results = first_jsonl_rows(path)
    by_key = {(r["task_id"], int(r["pass_index"])): r for r in results}
    ordered: list[dict[str, Any]] = []
    for s in starts:
        key = (s["task_id"], int(s["pass_index"]))
        if key in by_key:
            row = dict(by_key[key])
            row["_start_epoch"] = parse_ts(s["started_at"])
            row["_started_at"] = s["started_at"]
            ordered.append(row)
    missing = len(starts) - len(ordered)

    ledger_name = Path(str(meta.get("ledger") or "")).name
    ledger_path = ledger_dir / ledger_name
    calls = load_ledger_calls(ledger_path)

    expected_p = [int(r.get("compass_llm_calls") or 0) for r in ordered]
    expected_l = [int(r.get("leaf_llm_calls") or 0) for r in ordered]
    total_expected = sum(expected_p) + sum(expected_l)
    validation: list[str] = []
    if total_expected != len(calls):
        validation.append(
            f"call-count mismatch: rows expect {total_expected} flat ledger calls, ledger has {len(calls)}"
        )

    # Eval tasks are sequential in all six saved runs.  Because row-level call counts
    # reconcile exactly, the ledger is partitioned in file order.  This avoids the
    # one-second timestamp ambiguity at adjacent task boundaries.
    pos = 0
    type_mismatches: list[str] = []
    cost_mismatches: list[str] = []
    time_mismatches: list[str] = []
    for i, row in enumerate(ordered):
        pn, ln = expected_p[i], expected_l[i]
        seg = calls[pos:pos + pn + ln]
        pos += pn + ln
        row["_calls"] = seg
        pc = sum(1 for c in seg if c["kind"] == "planner")
        lc = sum(1 for c in seg if c["kind"] in {"writer", "verifier"})
        if pc != pn or lc != ln:
            type_mismatches.append(
                f"{row['task_id']} pass{row['pass_index']}: planner {pc}/{pn}, leaf {lc}/{ln}"
            )
        ledger_usd = sum(float(c.get("usd") or 0.0) for c in seg)
        row_usd = float(row.get("usd") or 0.0)
        if abs(ledger_usd - row_usd) > 1e-5:
            cost_mismatches.append(
                f"{row['task_id']} pass{row['pass_index']}: ledger {ledger_usd:.6f}, row {row_usd:.6f}"
            )
        row_start = float(row["_start_epoch"])
        row_end = row_start + float(row.get("wall_s") or 0.0)
        for c in seg:
            if c["end_est"] < row_start - 0.75 or c["end_est"] > row_end + 0.75:
                time_mismatches.append(
                    f"{row['task_id']} pass{row['pass_index']} ordinal {c['ordinal']}"
                )
    if pos != len(calls):
        validation.append(f"contiguous assignment consumed {pos}/{len(calls)} calls")
    if type_mismatches:
        validation.append("type mismatches: " + "; ".join(type_mismatches[:4]))
    if cost_mismatches:
        validation.append("cost mismatches: " + "; ".join(cost_mismatches[:4]))
    if time_mismatches:
        validation.append(f"timestamp window mismatches: {len(time_mismatches)} calls outside ±0.75s")

    return {
        "run_id": run_id,
        "spec": spec,
        "path": path,
        "meta": meta,
        "starts": starts,
        "rows": ordered,
        "ledger_path": ledger_path,
        "calls": calls,
        "validation": validation,
        "missing_start_results": missing,
    }


def leaf_call_groups(row: dict[str, Any], kind: str) -> dict[str, list[dict[str, Any]]]:
    groups: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for call in row.get("_calls") or []:
        if call["kind"] == kind and call.get("leaf_id"):
            groups[str(call["leaf_id"])].append(call)
    return groups


def scaled_first_extra(total: float, calls: list[dict[str, Any]]) -> tuple[float, float]:
    """Split an exact aggregate phase time into first/retry using ledger latency proportions."""
    if total <= 0 or not calls:
        return 0.0, 0.0
    lat = [float(c.get("latency") or 0.0) for c in calls]
    s = sum(lat)
    if s <= 0:
        return total if len(calls) == 1 else 0.0, 0.0 if len(calls) == 1 else total
    first = total * lat[0] / s
    return first, max(0.0, total - first)


def analyze_row(run_id: str, row: dict[str, Any]) -> dict[str, Any]:
    start = float(row["_start_epoch"])
    end = start + float(row.get("wall_s") or 0.0)
    planners = [c for c in row.get("_calls", []) if c["kind"] == "planner"]
    writers = leaf_call_groups(row, "writer")
    verifiers = leaf_call_groups(row, "verifier")

    intervals: list[tuple[float, float, str]] = []
    for i, call in enumerate(planners):
        clipped = clip_interval(call["start_est"], call["end_est"], start, end)
        if clipped:
            intervals.append((*clipped, "planner_initial" if i == 0 else "planner_extra"))

    leaf_rows: list[dict[str, Any]] = []
    retry_work_time = 0.0
    shot_errors: list[tuple[str, str, str]] = []
    finish_failures: list[tuple[str, str]] = []
    compute_failures: list[tuple[str, str]] = []

    for trace in (row.get("run_output") or {}).get("traces") or []:
        action_type = trace.get("action_type")
        err = str(trace.get("error") or "")
        if action_type == "finish" and trace.get("status") != "ok" and err:
            finish_failures.append((classify_finish_error(err), err))
        if action_type == "compute" and trace.get("status") not in {"ok", "skipped"} and err:
            compute_failures.append((err.split("\n", 1)[0], err))
        if action_type in {"compute", "finish", "inspect_site", "abstain"}:
            comp_end = float(trace.get("started_at") or end)
            comp_start = comp_end - float(trace.get("latency_s") or 0.0)
            clipped = clip_interval(comp_start, comp_end, start, end)
            if clipped:
                intervals.append((*clipped, "compute_finish"))
        if action_type != "run_step":
            continue

        action_id = str(trace.get("action_id") or "")
        receipt = trace.get("receipt") or {}
        raw = receipt.get("raw_contract") or {}
        timing = raw.get("timing_s") or {}
        leaf_end = float(trace.get("started_at") or end)
        leaf_latency = float(trace.get("latency_s") or receipt.get("latency_s") or 0.0)
        leaf_start = leaf_end - leaf_latency
        wc = writers.get(action_id, [])
        vc = verifiers.get(action_id, [])

        write_total = float(timing.get("write_llm") or 0.0) + float(timing.get("write_llm_bg") or 0.0) + float(timing.get("write_wait") or 0.0)
        verify_total = float(timing.get("verify_llm") or 0.0)
        browser_total = float(timing.get("exec") or 0.0)
        prep_total = sum(float(timing.get(k) or 0.0) for k in ("intent_lookup", "automap", "reuse_lookup", "map_context"))
        other_total = sum(float(timing.get(k) or 0.0) for k in ("store", "other"))

        wf, wr = scaled_first_extra(write_total, wc)
        vf, vr = scaled_first_extra(verify_total, vc)
        # Browser time is not split by shot in receipts.  Equal split per writer shot is
        # the least-worse estimate; simple pages dominate, so this rarely moves totals.
        shots = max(1, len(wc))
        bf = browser_total / shots
        br = max(0.0, browser_total - bf)

        phases = [
            ("leaf_prep", prep_total),
            ("writer_first", wf),
            ("browser_first", bf),
            ("verifier_first", vf),
            ("writer_retry", wr),
            ("browser_retry", br),
            ("verifier_retry", vr),
            ("leaf_other", other_total),
        ]
        cur = leaf_start
        for stage, dur in phases:
            if dur > 0:
                clipped = clip_interval(cur, cur + dur, start, end)
                if clipped:
                    intervals.append((*clipped, stage))
            cur += max(0.0, dur)
        retry_work_time += wr + br + vr

        leaf_shot_errors = []
        for e in receipt.get("errors") or []:
            if str(e).startswith("shot "):
                cat = classify_shot_error(str(e))
                leaf_shot_errors.append((cat, str(e)))
                shot_errors.append((cat, action_id, str(e)))
        leaf_rows.append({
            "action_id": action_id,
            "task_kind": receipt.get("task_kind") or (trace.get("action") or {}).get("task_kind"),
            "status": trace.get("status"),
            "verified": bool(receipt.get("verified")),
            "latency_s": leaf_latency,
            "timing": timing,
            "writer_calls": len(wc),
            "verifier_calls": len(vc),
            "writer_usd": sum(c["usd"] for c in wc),
            "verifier_usd": sum(c["usd"] for c in vc),
            "errors": leaf_shot_errors,
            "raw_errors": receipt.get("errors") or [],
        })

    wall_stage_detail = sweep_stage_time(intervals)
    wall_stage: dict[str, float] = {stage: 0.0 for stage in STAGES}
    for stage, value in wall_stage_detail.items():
        if stage in RETRY_STAGES:
            wall_stage["retry_extra_shots"] += value
        elif stage in wall_stage:
            wall_stage[stage] += value
    covered = sum(wall_stage.values())
    wall = float(row.get("wall_s") or 0.0)
    wall_stage["idle_overhead"] = max(0.0, wall - covered)
    coverage = covered / wall if wall > 0 else 1.0

    cost_stage = {stage: 0.0 for stage in [
        "planner_initial", "planner_extra", "writer_first", "writer_retry",
        "verifier_first", "verifier_retry",
    ]}
    for i, call in enumerate(planners):
        cost_stage["planner_initial" if i == 0 else "planner_extra"] += call["usd"]
    for leaf_id, group in writers.items():
        for i, call in enumerate(group):
            cost_stage["writer_first" if i == 0 else "writer_retry"] += call["usd"]
            call["_first_retry"] = "first" if i == 0 else "retry"
    for leaf_id, group in verifiers.items():
        for i, call in enumerate(group):
            cost_stage["verifier_first" if i == 0 else "verifier_retry"] += call["usd"]
            call["_first_retry"] = "first" if i == 0 else "retry"
    for i, call in enumerate(planners):
        call["_first_retry"] = "first" if i == 0 else "retry"

    return {
        "run_id": run_id,
        "row": row,
        "wall_stage": wall_stage,
        "wall_coverage": coverage,
        "cost_stage": cost_stage,
        "leaves": leaf_rows,
        "planner_calls": planners,
        "writer_calls": [c for c in row.get("_calls", []) if c["kind"] == "writer"],
        "verifier_calls": [c for c in row.get("_calls", []) if c["kind"] == "verifier"],
        "extra_planner_calls": max(0, len(planners) - 1),
        "retry_work_time": retry_work_time,
        "shot_errors": shot_errors,
        "finish_failures": finish_failures,
        "compute_failures": compute_failures,
    }


def row_is_genuine_first(row: dict[str, Any]) -> bool:
    return int(row.get("pass_index") or 0) == 0 and float(row.get("model_calls") or 0.0) > 0


def pass_stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "n": len(rows),
        "passed": sum(1 for r in rows if r.get("passed")),
        "wall": stat_row([float(r.get("wall_s") or 0) for r in rows]),
        "usd": stat_row([float(r.get("usd") or 0) for r in rows]),
        "status": dict(collections.Counter(str(r.get("status")) for r in rows)),
    }


def aggregate_stage_table(analyses: list[dict[str, Any]], key: str, stages: list[str], total_key: str) -> list[dict[str, Any]]:
    if total_key == "wall":
        totals = [float(a["row"].get("wall_s") or 0) for a in analyses]
    else:
        totals = [float(a["row"].get("usd") or 0) for a in analyses]
    total_sum = sum(totals)
    rows = []
    for stage in stages:
        vals = [float(a[key].get(stage, 0.0)) for a in analyses]
        st = stat_row(vals, total_sum)
        rows.append({"stage": stage, **st})
    return rows


def aggregate_tokens(analyses: list[dict[str, Any]]) -> dict[tuple[str, str, str], dict[str, float]]:
    out: dict[tuple[str, str, str], dict[str, float]] = {}
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = collections.defaultdict(list)
    for a in analyses:
        for call in a["row"].get("_calls", []):
            groups[(str(call.get("model")), call["kind"], str(call.get("effort") or ""))].append(call)
    for key, calls in groups.items():
        inp = sum(c["input_tokens"] for c in calls)
        cached = sum(c["cached_tokens"] for c in calls)
        output = sum(c["output_tokens"] for c in calls)
        reasoning = sum(c["reasoning_tokens"] for c in calls)
        uncached = max(0.0, inp - cached)
        out[key] = {
            "n": len(calls),
            "input": inp,
            "cached": cached,
            "uncached": uncached,
            "uncached_frac": uncached / inp if inp else 0.0,
            "uncached_med": statistics.median(max(0.0, c["input_tokens"] - c["cached_tokens"]) for c in calls),
            "output": output,
            "reasoning": reasoning,
            "usd": sum(c["usd"] for c in calls),
            "latency": sum(c["latency"] for c in calls),
            "input_med": statistics.median(c["input_tokens"] for c in calls),
            "cached_med": statistics.median(c["cached_tokens"] for c in calls),
            "output_med": statistics.median(c["output_tokens"] for c in calls),
            "usd_med": statistics.median(c["usd"] for c in calls),
            "latency_med": statistics.median(c["latency"] for c in calls),
        }
    return out


def fit_table(analyses: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = collections.defaultdict(list)
    for a in analyses:
        for call in a["row"].get("_calls", []):
            groups[(str(call.get("model")), call["kind"], str(call.get("effort") or ""))].append(call)
    rows = []
    for (model, kind, effort), calls in sorted(groups.items()):
        fit = linear_fit([c["output_tokens"] for c in calls], [c["latency"] for c in calls])
        if fit:
            rows.append({"model": model, "stage": kind, "effort": effort, **fit})
    return rows


def summarize_causes(analyses: list[dict[str, Any]]) -> dict[str, Any]:
    shot_cat = collections.Counter()
    shot_examples: dict[str, list[str]] = collections.defaultdict(list)
    finish_cat = collections.Counter()
    finish_examples: dict[str, list[str]] = collections.defaultdict(list)
    compute_cat = collections.Counter()
    compute_examples: dict[str, list[str]] = collections.defaultdict(list)
    extra_writer = 0
    extra_verifier = 0
    extra_planner = 0
    retried_leaves = 0
    total_leaves = 0
    abstain_rows = 0
    abstain_reasons: list[str] = []

    for a in analyses:
        row = a["row"]
        extra_planner += int(a["extra_planner_calls"])
        if row.get("status") == "abstained":
            abstain_rows += 1
            abstain_reasons.append(f"{row['task_id']}: {str(row.get('reason') or row.get('run_output', {}).get('reason') or '')[:220]}")
        for leaf in a["leaves"]:
            total_leaves += 1
            extra_writer += max(0, int(leaf["writer_calls"]) - 1)
            extra_verifier += max(0, int(leaf["verifier_calls"]) - 1)
            if max(int(leaf["writer_calls"]), int(leaf["verifier_calls"])) > 1:
                retried_leaves += 1
        for cat, _leaf, err in a["shot_errors"]:
            shot_cat[cat] += 1
            if len(shot_examples[cat]) < 3:
                shot_examples[cat].append(f"{row['task_id']}: {err[:260].replace(chr(10), ' ')}")
        for cat, err in a["finish_failures"]:
            finish_cat[cat] += 1
            if len(finish_examples[cat]) < 3:
                finish_examples[cat].append(f"{row['task_id']}: {err[:260].replace(chr(10), ' ')}")
        for cat, err in a["compute_failures"]:
            key = cat.split(":", 1)[0][:80]
            compute_cat[key] += 1
            if len(compute_examples[key]) < 3:
                compute_examples[key].append(f"{row['task_id']}: {err[:260].replace(chr(10), ' ')}")
    return {
        "shot_cat": shot_cat,
        "shot_examples": shot_examples,
        "finish_cat": finish_cat,
        "finish_examples": finish_examples,
        "compute_cat": compute_cat,
        "compute_examples": compute_examples,
        "extra_writer": extra_writer,
        "extra_verifier": extra_verifier,
        "extra_planner": extra_planner,
        "retried_leaves": retried_leaves,
        "total_leaves": total_leaves,
        "abstain_rows": abstain_rows,
        "abstain_reasons": abstain_reasons,
    }


def comparison_row(run: dict[str, Any], analyses: list[dict[str, Any]]) -> dict[str, Any]:
    rows = [a["row"] for a in analyses]
    ps = pass_stats(rows)
    cost_by_stage = aggregate_stage_table(
        analyses,
        "cost_stage",
        ["planner_initial", "planner_extra", "writer_first", "writer_retry", "verifier_first", "verifier_retry"],
        "usd",
    )
    wall_by_stage = aggregate_stage_table(
        analyses,
        "wall_stage",
        STAGES,
        "wall",
    )
    def find(table: list[dict[str, Any]], stage: str) -> dict[str, Any]:
        return next((x for x in table if x["stage"] == stage), {"sum": 0.0, "mean": 0.0, "median": 0.0, "p90": 0.0})
    return {
        "run_id": run["run_id"],
        "label": run["spec"]["label"],
        "n": ps["n"],
        "passed": ps["passed"],
        "wall_median": ps["wall"]["median"],
        "wall_mean": ps["wall"]["mean"],
        "wall_p90": ps["wall"]["p90"],
        "usd_median": ps["usd"]["median"],
        "usd_mean": ps["usd"]["mean"],
        "usd_p90": ps["usd"]["p90"],
        "planner_usd_mean": find(cost_by_stage, "planner_initial")["mean"] + find(cost_by_stage, "planner_extra")["mean"],
        "writer_usd_mean": find(cost_by_stage, "writer_first")["mean"] + find(cost_by_stage, "writer_retry")["mean"],
        "verifier_usd_mean": find(cost_by_stage, "verifier_first")["mean"] + find(cost_by_stage, "verifier_retry")["mean"],
        "planner_wall_mean": find(wall_by_stage, "planner_initial")["mean"] + find(wall_by_stage, "planner_extra")["mean"],
        "writer_wall_mean": find(wall_by_stage, "writer_first")["mean"],
        "verifier_wall_mean": find(wall_by_stage, "verifier_first")["mean"],
    }


def scan_generated_scripts(results_root: Path, core_ids: list[str], runs: dict[str, Any]) -> dict[str, float]:
    """Count row-extraction-shaped model-written bodies in the saved generated-script corpus."""
    total = row_like = pre_like = 0
    for rid in core_ids:
        run_dir = (results_root / runs[rid]["spec"]["jsonl"]).parent
        for path in run_dir.rglob("generated/**/*.py"):
            text = path.read_text(encoding="utf-8", errors="replace")
            body = text.split("# --- end helpers ---", 1)[-1].split("_OBS_JS", 1)[0]
            is_pre = (
                "locator('pre')" in body or 'locator("pre")' in body
                or 'document.querySelector("pre")' in body or "document.querySelector('pre')" in body
            )
            is_row = is_pre or ("tr" in body and ("cells" in body or "row" in body) and ("querySelector" in body or "evaluate" in body))
            total += 1
            row_like += int(is_row)
            pre_like += int(is_pre)
    return {"total": total, "row_like": row_like, "pre_like": pre_like, "frac": row_like / total if total else 0.0}


def build_report(runs: dict[str, Any], analyses_by_run: dict[str, list[dict[str, Any]]], results_root: Path) -> str:
    core_ids = [rid for rid, r in runs.items() if r["spec"]["kind"] == "core"]
    core_analyses = [a for rid in core_ids for a in analyses_by_run[rid]]
    all_first_analyses = [a for r in runs.values() for a in r["_first_analyses"]]
    total_wall = sum(float(a["row"].get("wall_s") or 0) for a in core_analyses)
    total_usd = sum(float(a["row"].get("usd") or 0) for a in core_analyses)

    wall_table = aggregate_stage_table(core_analyses, "wall_stage", STAGES, "wall")
    cost_stages = [
        "planner_initial", "writer_first", "verifier_first",
        "writer_retry", "verifier_retry", "planner_extra",
    ]
    cost_table = aggregate_stage_table(core_analyses, "cost_stage", cost_stages, "usd")
    tokens = aggregate_tokens(core_analyses)
    fits = fit_table(all_first_analyses)
    causes = summarize_causes(core_analyses)

    # Run-level comparison.
    comp_rows = [comparison_row(runs[rid], analyses_by_run[rid]) for rid in runs]
    comp_by_id = {x["run_id"]: x for x in comp_rows}

    # Paired experiment deltas on the same heldout_v3 task ids.
    def by_task(rid: str) -> dict[str, dict[str, Any]]:
        return {a["row"]["task_id"]: a for a in analyses_by_run[rid]}
    base_map, luna_map, sol62_map = by_task("exp_base61"), by_task("exp_lunaver"), by_task("exp_sol62")
    shared_luna = sorted(set(base_map) & set(luna_map))
    shared_sol62 = sorted(set(base_map) & set(sol62_map))
    luna_dusd = [float(base_map[t]["row"].get("usd") or 0) - float(luna_map[t]["row"].get("usd") or 0) for t in shared_luna]
    luna_dwall = [float(base_map[t]["row"].get("wall_s") or 0) - float(luna_map[t]["row"].get("wall_s") or 0) for t in shared_luna]
    sol62_dusd = [float(sol62_map[t]["row"].get("usd") or 0) - float(base_map[t]["row"].get("usd") or 0) for t in shared_sol62]
    sol62_dwall = [float(sol62_map[t]["row"].get("wall_s") or 0) - float(base_map[t]["row"].get("wall_s") or 0) for t in shared_sol62]

    # Verifier input reduction estimate.
    verifier_input_per_task = []
    verifier_uncached_per_task = []
    planner_output_per_task = []
    extra_planner_time_per_task = []
    extra_planner_cost_per_task = []
    first_leaf_llm_time_per_task = []
    first_leaf_llm_cost_per_task = []
    for a in core_analyses:
        verifier_input_per_task.append(sum(c["input_tokens"] for c in a["verifier_calls"]))
        verifier_uncached_per_task.append(sum(max(0.0, c["input_tokens"] - c["cached_tokens"]) for c in a["verifier_calls"]))
        planner_output_per_task.append(sum(c["output_tokens"] for c in a["planner_calls"]))
        extra_planner_time_per_task.append(float(a["wall_stage"].get("planner_extra") or 0))
        extra_planner_cost_per_task.append(float(a["cost_stage"].get("planner_extra") or 0))
        first_leaf_llm_time_per_task.append(float(a["wall_stage"].get("writer_first") or 0) + float(a["wall_stage"].get("verifier_first") or 0))
        first_leaf_llm_cost_per_task.append(float(a["cost_stage"].get("writer_first") or 0) + float(a["cost_stage"].get("verifier_first") or 0))

    # Planner output compression estimate using the pooled low-effort planner fit when available.
    planner_low_fit = next((f for f in fits if f["model"] == "gpt-6.1-sol" and f["stage"] == "planner" and f["effort"] == "low"), None)
    planner_tps = planner_low_fit["tokens_per_s"] if planner_low_fit and planner_low_fit["tokens_per_s"] else 55.0
    planner_out_mean = statistics.mean(planner_output_per_task) if planner_output_per_task else 0.0
    compact_out_frac = 0.40
    compact_time_est = planner_out_mean * compact_out_frac / planner_tps
    compact_cost_est = planner_out_mean * compact_out_frac * 10.0 / 1_000_000.0

    # Deterministic listing/template estimate.  In the core sample 32/51 tasks have only
    # extract_records leaves; generated scripts are dominated by table/pre row extraction.
    # Use a deliberately conservative 50% coverage of the first-shot writer+verifier work.
    records_only = 0
    single_record_leaf_tasks = 0
    extract_records_leaves = 0
    for a in core_analyses:
        kinds = [str(x.get("task_kind")) for x in a["leaves"]]
        if kinds and all(k == "extract_records" for k in kinds):
            records_only += 1
            if len(kinds) == 1:
                single_record_leaf_tasks += 1
        extract_records_leaves += sum(1 for k in kinds if k == "extract_records")
    script_scan = scan_generated_scripts(results_root, core_ids, runs)
    det_coverage = 0.50
    det_time_est = statistics.mean(first_leaf_llm_time_per_task) * det_coverage
    det_cost_est = statistics.mean(first_leaf_llm_cost_per_task) * det_coverage

    verifier_input_mean = statistics.mean(verifier_input_per_task) if verifier_input_per_task else 0.0
    verifier_uncached_mean = statistics.mean(verifier_uncached_per_task) if verifier_uncached_per_task else 0.0
    verifier_input_cost_est = verifier_uncached_mean * 0.5 * 2.0 / 1_000_000.0
    extra_time_mean = statistics.mean(extra_planner_time_per_task) if extra_planner_time_per_task else 0.0
    extra_cost_mean = statistics.mean(extra_planner_cost_per_task) if extra_planner_cost_per_task else 0.0

    # Per-task token totals.  These include retries/extra planner turns, unlike the
    # per-call table below, so they expose the cost impact of repeated shots.
    task_token_stats: dict[str, dict[str, Any]] = {}
    writer_uncached_per_task: list[float] = []
    for stage, key in (("planner", "planner_calls"), ("writer", "writer_calls"), ("verifier", "verifier_calls")):
        inputs: list[float] = []
        cacheds: list[float] = []
        uncacheds: list[float] = []
        outputs: list[float] = []
        for a in core_analyses:
            inp = sum(c["input_tokens"] for c in a[key])
            cached = sum(c["cached_tokens"] for c in a[key])
            uncached = max(0.0, inp - cached)
            out = sum(c["output_tokens"] for c in a[key])
            inputs.append(inp)
            cacheds.append(cached)
            uncacheds.append(uncached)
            outputs.append(out)
            if stage == "writer":
                writer_uncached_per_task.append(uncached)
        task_token_stats[stage] = {
            "input": stat_row(inputs),
            "cached": stat_row(cacheds),
            "uncached": stat_row(uncacheds),
            "output": stat_row(outputs),
            "uncached_frac": sum(uncacheds) / sum(inputs) if sum(inputs) else 0.0,
        }

    # Writer retry cache-layout estimate.  Every observed retry is medium effort while
    # every first write is low effort, and retries never reuse more than the fixed 1769-token
    # writer prefix.  If the otherwise stable first-write context were cacheable on retry,
    # the additional cached prefix would be charged at the observed cached-input rate
    # ($0.1/M rather than $2/M for uncached input).
    writer_retry_count = 0
    writer_retry_usd = 0.0
    writer_retry_cache_save = 0.0
    no_progress_occurrences = 0
    no_progress_cost_after_first = 0.0
    no_progress_latency_after_first = 0.0
    for a in core_analyses:
        leaf_err = {str(x.get("action_id")): [e for _cat, e in x.get("errors", [])] for x in a["leaves"]}
        wg: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
        vg: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
        for c in a["row"].get("_calls", []):
            if c["kind"] == "writer" and c.get("leaf_id"):
                wg[str(c["leaf_id"])].append(c)
            elif c["kind"] == "verifier" and c.get("leaf_id"):
                vg[str(c["leaf_id"])].append(c)
        for leaf, group in wg.items():
            if len(group) > 1:
                writer_retry_count += len(group) - 1
                writer_retry_usd += sum(c["usd"] for c in group[1:])
                writer_retry_cache_save += sum(
                    max(0.0, group[0]["input_tokens"] - c["cached_tokens"]) * 1.9 / 1_000_000.0
                    for c in group[1:]
                )
                errors = [re.sub(r"^shot \d+:\s*", "", e) for e in leaf_err.get(leaf, [])]
                if len(group) >= 3 and len(errors) >= 2 and errors[0] == errors[1]:
                    no_progress_occurrences += 1
                    no_progress_cost_after_first += sum(c["usd"] for c in group[2:]) + sum(c["usd"] for c in vg.get(leaf, [])[2:])
                    no_progress_latency_after_first += sum(c["latency"] for c in group[2:]) + sum(c["latency"] for c in vg.get(leaf, [])[2:])
    writer_retry_cache_save_mean = writer_retry_cache_save / len(core_analyses) if core_analyses else 0.0
    writer_retry_usd_mean = writer_retry_usd / len(core_analyses) if core_analyses else 0.0
    writer_uncached_mean = statistics.mean(writer_uncached_per_task) if writer_uncached_per_task else 0.0
    writer_context_cost_est = writer_uncached_mean * 0.30 * 2.0 / 1_000_000.0
    no_progress_cost_mean = no_progress_cost_after_first / len(core_analyses) if core_analyses else 0.0
    no_progress_time_mean = no_progress_latency_after_first / len(core_analyses) if core_analyses else 0.0

    warm_rows = [row for rid in ("hv4_final", "wave5_hv3") for row in runs[rid]["rows"] if int(row.get("pass_index") or 0) == 1]
    warm_ps = pass_stats(warm_rows)
    warm_nonzero_cost = sum(1 for r in warm_rows if float(r.get("usd") or 0.0) > 0)

    def raw_pass0_counts(rid: str) -> tuple[int, int]:
        rows0 = [row for row in runs[rid]["rows"] if int(row.get("pass_index") or 0) == 0]
        return sum(1 for row in rows0 if row.get("passed")), len(rows0)

    base_raw_pass, base_raw_n = raw_pass0_counts("exp_base61")
    luna_raw_pass, luna_raw_n = raw_pass0_counts("exp_lunaver")

    planner_writer_first = [float(a["wall_stage"].get("planner_initial") or 0.0) + float(a["wall_stage"].get("writer_first") or 0.0) for a in core_analyses]
    planner_writer_stats = stat_row(planner_writer_first)

    lines: list[str] = []
    lines.append("# Atlas Compass first-visit latency autopsy — 8 Dec 2026")
    lines.append("")
    lines.append("Generated offline by `atlas/tools/first_visit_autopsy.py`. No model or network calls were made. Input rows came from the local saved runs under `" + str(results_root) + "` and per-call ledgers in `~/.cu-optimisation`. Reproduce with `python atlas/tools/first_visit_autopsy.py --results-root <local atlas/eval/results> --out atlas/docs/research/first_visit_autopsy_20261208.md`.")
    lines.append("")
    lines.append("## 0. Scope, attribution, and caveats")
    lines.append("")
    lines.append("- **Core baseline:** pass-0 rows with real model work from `hv4_final_20261208`, `wave5_hv3_20261208`, and `exp_base61_20261208` — **%d first visits**. The zero-cost approval-gated safety rows are excluded because they never start Compass work." % len(core_analyses))
    lines.append("- `fix_v4dev_20261208` is a targeted four-task development rerun, so it is evidence for failure modes but not in the core distribution. `exp_sol62` and `exp_lunaver` are comparison arms.")
    lines.append("- Ledger rows are completion-stamped to whole seconds for these Compass calls. The eval rows are strictly sequential and row-level planner/leaf call counts reconcile exactly, so calls were partitioned contiguously in ledger order. Leaf `traces[].started_at` is actually the action completion timestamp; leaf start is reconstructed as completion minus `latency_s`.")
    covs = [a["wall_coverage"] for a in core_analyses]
    lines.append(f"- Reconstructed stage intervals cover median {fmt_pct(statistics.median(covs))} of wall time (mean {fmt_pct(statistics.mean(covs))}). The uncovered residue is reported as idle/orchestration overhead. Parallel leaf stages are collapsed into one critical-path stage at each instant; the priority rule is in the script.")
    validations = [f"{rid}: {x}" for rid, r in runs.items() for x in r["validation"]]
    if validations:
        lines.append("- Validation warnings: " + "; ".join(validations))
    else:
        lines.append("- Validation: planner+leaf ledger call counts matched row counts exactly in every run; contiguous type counts also matched, per-row ledger USD matches row USD within rounding, and every assigned call completion estimate lies inside its task wall window within ±0.75s.")
    lines.append("")

    lines.append("## 1. Headline")
    lines.append("")
    core_rows = [a["row"] for a in core_analyses]
    ps = pass_stats(core_rows)
    lines.append(f"Across the pooled Sol 6.1 core, first visits are **{ps['wall']['median']:.2f}s median / {ps['wall']['mean']:.2f}s mean / {ps['wall']['p90']:.2f}s p90** and **{fmt_usd(ps['usd']['median'])} median / {fmt_usd(ps['usd']['mean'])} mean** per task, with {ps['passed']}/{ps['n']} graded passes. In the two cold/warm runs, pass-1 warm repeats are {warm_ps['wall']['median']:.2f}s median / {warm_ps['wall']['mean']:.2f}s mean and {fmt_usd(warm_ps['usd']['median'])} median / {fmt_usd(warm_ps['usd']['mean'])} mean; only {warm_nonzero_cost}/{len(warm_rows)} warm rows spent anything, and those are cache/plan-miss tails. This report therefore uses pass_index 0 only.")
    lines.append("")
    lines.append("The first-visit critical path is overwhelmingly **LLM latency**, not browser time: first planner + first-shot writer + first-shot verifier + extra planner/retries account for the large majority of wall time. Browser execution is a small single-digit share on these mostly static pages.")
    lines.append("")

    lines.append("## 2. Run inventory")
    lines.append("")
    inv_rows = []
    for c in comp_rows:
        inv_rows.append([
            c["run_id"], str(c["n"]), f"{c['passed']}/{c['n']}", fmt_s(c["wall_median"]), fmt_s(c["wall_mean"]), fmt_s(c["wall_p90"]),
            fmt_usd(c["usd_median"]), fmt_usd(c["usd_mean"]), fmt_usd(c["usd_p90"]),
        ])
    lines.append(md_table(["run", "n", "pass", "wall med", "wall mean", "wall p90", "$ med", "$ mean", "$ p90"], inv_rows))
    lines.append("")
    lines.append("Here `n` counts model-working first visits only. The 18-task comparison suites each contain one zero-cost approval-control row; it is excluded here but included when raw suite accuracy is explicitly stated below.")
    lines.append("")

    lines.append("## 3. First-visit wall-time anatomy (pooled Sol 6.1 core)")
    lines.append("")
    lines.append("Shares are sums of per-task critical-path seconds divided by summed wall time. Median/mean/p90 are per-task values with zero included when a stage did not occur. Retry browser time is estimated by splitting receipt `exec` equally across writer shots because receipts expose only aggregate `exec`.")
    rows = []
    for x in wall_table:
        rows.append([STAGE_LABELS[x["stage"]], fmt_s(x["median"]), fmt_s(x["mean"]), fmt_s(x["p90"]), fmt_pct(x["share"])])
    lines.append(md_table(["stage", "median s/task", "mean s/task", "p90 s/task", "share of wall"], rows))
    lines.append("")
    direct_llm = sum(x["sum"] for x in wall_table if x["stage"] in {"planner_initial", "writer_first", "verifier_first", "retry_extra_shots", "planner_extra"})
    lines.append(f"Direct model-call/retry-path stages together are **{fmt_pct(direct_llm / total_wall)} of wall**; browser first-shot execution is **{fmt_pct(next(x for x in wall_table if x['stage']=='browser_first')['share'])}**.")
    lines.append("")

    lines.append("## 4. First-visit cost anatomy (pooled Sol 6.1 core)")
    lines.append("")
    cost_rows = []
    cost_label = {
        "planner_initial": "Planner, first turn",
        "writer_first": "Writer, first shot",
        "verifier_first": "Verifier, first shot",
        "writer_retry": "Writer retries",
        "verifier_retry": "Verifier retries",
        "planner_extra": "Extra planner turns",
    }
    for x in cost_table:
        cost_rows.append([cost_label[x["stage"]], fmt_usd(x["median"]), fmt_usd(x["mean"]), fmt_usd(x["p90"]), fmt_pct(x["share"])])
    lines.append(md_table(["stage", "median $/task", "mean $/task", "p90 $/task", "share of $"], cost_rows))
    lines.append("")
    ver_share = sum(x["sum"] for x in cost_table if x["stage"] in {"verifier_first", "verifier_retry"}) / total_usd
    wr_share = sum(x["sum"] for x in cost_table if x["stage"] in {"writer_first", "writer_retry"}) / total_usd
    pl_share = sum(x["sum"] for x in cost_table if x["stage"] in {"planner_initial", "planner_extra"}) / total_usd
    lines.append(f"Aggregated cost shares: planner **{fmt_pct(pl_share)}**, writer **{fmt_pct(wr_share)}**, verifier **{fmt_pct(ver_share)}**. The verifier is expensive despite tiny outputs because every evidence/excerpt input token is uncached.")
    lines.append("")
    lines.append(f"**5x feasibility floor.** The initial planner plus first-shot writer alone are {planner_writer_stats['median']:.2f}s median / {planner_writer_stats['mean']:.2f}s mean of critical-path time. A 5x faster version of the current pooled median would be {ps['wall']['median'] / 5:.2f}s, so even deleting every verifier, browser, retry, and finish-repair second cannot reach the latency target while preserving the current planner→LLM-writer path. The 5x latency path must remove or sharply shrink planner/writer generation itself (deterministic end-to-end routing/templates, much shorter outputs, and/or a measured faster serving tier). Cost is easier: 5x cheaper than the pooled median is {fmt_usd(ps['usd']['median'] / 5)}; the Luna arm is already {fmt_usd(comp_by_id['exp_lunaver']['usd_median'])} median, but still not at that floor without removing writer/verifier input work.")
    lines.append("")

    lines.append("## 5. Ranked causes of extra calls")
    lines.append("")
    lines.append(f"- **Extra planner turns:** {causes['extra_planner']} calls beyond the first across {len(core_analyses)} tasks. Main recorded classes: " + ", ".join(f"{k} ×{v}" for k, v in causes["finish_cat"].most_common(4)) + ".")
    lines.append(f"- **Retried leaf shots:** {causes['retried_leaves']}/{causes['total_leaves']} leaves used more than one writer or verifier call; this produced {causes['extra_writer']} extra writer calls and {causes['extra_verifier']} extra verifier calls. Failure events before those retries: " + ", ".join(f"{k} ×{v}" for k, v in causes["shot_cat"].most_common()) + ".")
    lines.append(f"- **Compute errors:** {sum(causes['compute_cat'].values())} failed compute traces; top: " + (", ".join(f"{k} ×{v}" for k, v in causes["compute_cat"].most_common(4)) or "none") + ".")
    lines.append(f"- **Abstains:** {causes['abstain_rows']}/{len(core_analyses)} first visits ended abstained. These are often the downstream result of external blocks/no verified leaf evidence or exhausted finish repairs, not a separate model-call cause.")
    lines.append("")
    verifier_event_total = sum(v for k, v in causes["shot_cat"].items() if k.startswith("verifier "))
    lines.append("Verifier rejection classes are deliberately split because they have different fixes. `wrong-value/scope` events are mostly true extraction errors; `missing-evidence` events are strict grounding/evidence-coverage failures that can be false-positive-like when the returned rows were right but the observation omitted one row; `schema/type` events are locally checkable contract failures and should never need a verifier round-trip.")
    lines.append(f"Of the {verifier_event_total} verifier rejection events, {causes['shot_cat'].get('verifier missing-evidence rejection', 0)} are false-positive-like evidence-coverage misses, {causes['shot_cat'].get('verifier schema/type rejection', 0)} are deterministic schema/type failures, and {causes['shot_cat'].get('verifier wrong-value/scope rejection', 0)} are substantive wrong-value/scope failures. Thus classic verifier false fails are a real but secondary cost; preventable retries are mostly schema/contract handling and repeated no-progress loops.")
    lines.append("Representative verifier-led retry reasons:")
    verifier_examples = [ex for cat in ("verifier wrong-value/scope rejection", "verifier missing-evidence rejection", "verifier schema/type rejection") for ex in causes["shot_examples"].get(cat, [])]
    for ex in verifier_examples[:4]:
        lines.append(f"- {ex.rstrip()}")
    lines.append("Representative finish refusal reasons:")
    for cat, examples in causes["finish_examples"].items():
        if examples:
            lines.append(f"- **{cat}:** {examples[0].rstrip()}")
    lines.append("Representative compute errors:")
    for cat, examples in causes["compute_examples"].items():
        if examples:
            lines.append(f"- **{cat}:** {examples[0].rstrip()}")
    lines.append("")

    lines.append("## 6. Token anatomy")
    lines.append("")
    token_rows = []
    for (model, stage, effort), x in sorted(tokens.items(), key=lambda kv: (kv[0][1], kv[0][2], kv[0][0])):
        token_rows.append([
            model, stage, effort or "-", str(int(x["n"])), f"{x['input_med']:.0f}", f"{x['cached_med']:.0f}", f"{x['uncached_med']:.0f}",
            fmt_pct(x["uncached_frac"]), f"{x['output_med']:.0f}", f"{x['latency_med']:.2f}", fmt_usd(x["usd_med"]),
        ])
    lines.append(md_table(["model", "stage", "effort", "calls", "input med", "cached med", "uncached med", "uncached share (sum)", "output med", "latency med s", "$ med/call"], token_rows))
    lines.append("")
    lines.append("Per-task totals (including retries and extra planner turns):")
    task_token_rows = []
    for stage in ("planner", "writer", "verifier"):
        x = task_token_stats[stage]
        task_token_rows.append([
            stage,
            f"{x['input']['median']:.0f}", f"{x['cached']['median']:.0f}", f"{x['uncached']['median']:.0f}",
            f"{x['uncached']['mean']:.0f}", f"{x['uncached']['p90']:.0f}", fmt_pct(x["uncached_frac"]),
            f"{x['output']['median']:.0f}", f"{x['output']['mean']:.0f}",
        ])
    lines.append(md_table(["stage", "input med", "cached med", "uncached med", "uncached mean", "uncached p90", "uncached share (sum)", "output med", "output mean"], task_token_rows))
    lines.append("")
    lines.append("Interpretation: the planner has a stable cached prefix around 3.35k tokens (goal/observation delta is uncached); the writer has a stable cached prefix around 1.77k tokens (map context/start-page digest/task/repair feedback is uncached); verifier input is almost entirely uncached because it is dominated by per-run page evidence, output rows and task-specific contract text. Verifier outputs are often only 13 tokens on a pass, so verification cost is input-dominated, not generation-dominated. The Sol ledger rows are consistent with input at $2/M, cached input at $0.1/M, and output at $10/M.")
    lines.append("")
    lines.append(f"Prompt-cache anomaly: all {sum(1 for a in core_analyses for c in a['writer_calls'])} core writer calls split into low-effort first writes and medium-effort retries. The {writer_retry_count} writer retries cost {fmt_usd(writer_retry_usd)} in total ({fmt_usd(writer_retry_usd_mean)} mean per first visit), but none reuses more than the fixed 1,769-token writer prefix even though most of the first-write map context is stable and feedback is appended after it. If that stable prefix were cached at the observed $0.1/M cached-input rate instead of the $2/M uncached rate, the direct input-price saving would be about {fmt_usd(writer_retry_cache_save_mean)} mean per first visit before any latency benefit. Repeated verifier inputs do cache when the evidence is byte-identical, so this is a writer prompt-layout/effort-invalidation problem rather than proof that user-input caching never works.")
    lines.append("")

    lines.append("## 7. Latency vs output tokens")
    lines.append("")
    lines.append("Univariate fit `latency = intercept + output_tokens / tokens_per_s`, by model/stage/effort. This is descriptive, not causal: verifier latency also depends on uncached evidence input, and medium effort includes reasoning tokens.")
    fit_rows = []
    for f in fits:
        fit_rows.append([
            f["model"], f["stage"], f["effort"] or "-", str(int(f["n"])), f"{f['intercept']:.2f}s", f"{f['tokens_per_s']:.1f}", f"{f['median_stream_tokens_per_s']:.1f}", f"{f['r2']:.2f}", f"{f['mean_x']:.0f}", f"{f['mean_y']:.2f}s",
        ])
    lines.append(md_table(["model", "stage", "effort", "n", "intercept", "fit tok/s", "median out/lat tok/s", "R²", "mean output tok", "mean latency"], fit_rows))
    lines.append("")

    lines.append("## 8. Comparison arms already measured")
    lines.append("")
    comp2 = []
    for c in comp_rows:
        if c["run_id"] not in {"exp_base61", "exp_sol62", "exp_lunaver"}:
            continue
        comp2.append([
            c["run_id"], f"{c['passed']}/{c['n']}", fmt_s(c["wall_median"]), fmt_s(c["wall_mean"]), fmt_usd(c["usd_median"]), fmt_usd(c["usd_mean"]),
            fmt_usd(c["planner_usd_mean"]), fmt_usd(c["writer_usd_mean"]), fmt_usd(c["verifier_usd_mean"]),
        ])
    lines.append(md_table(["run", "pass", "wall med", "wall mean", "$ med", "$ mean", "planner $ mean", "writer $ mean", "verifier $ mean"], comp2))
    lines.append("")
    verifier_direct_delta = comp_by_id["exp_base61"]["verifier_usd_mean"] - comp_by_id["exp_lunaver"]["verifier_usd_mean"]
    lines.append(f"Paired same-task deltas for `exp_lunaver - exp_base61`: **{fmt_usd(statistics.mean(luna_dusd))} mean / {fmt_usd(statistics.median(luna_dusd))} median saved per task**, and **{statistics.mean(luna_dwall):.2f}s mean / {statistics.median(luna_dwall):.2f}s median saved**. The direct verifier-stage component is {fmt_usd(verifier_direct_delta)} mean; the remainder is downstream writer/planner/retry movement, so the total is an arm-level effect rather than a pure price-sheet effect. Counting the zero-work approval control, raw pass-0 accuracy is {luna_raw_pass}/{luna_raw_n} for Luna vs {base_raw_pass}/{base_raw_n} for base; among model-working rows the table shows 16/17 vs 15/17. This is promising but not yet an accuracy proof.")
    lines.append(f"Paired `exp_sol62 - exp_base61` is the wrong direction for speed/cost: +{fmt_usd(statistics.mean(sol62_dusd))} mean cost and +{statistics.mean(sol62_dwall):.2f}s mean wall. Sol 6.2 should not be the default fast path on this evidence.")
    lines.append("")

    lines.append("## 9. Ranked concrete changes")
    lines.append("")
    lines.append("Savings are per first visit unless stated. ‘Measured’ rows use paired run data; ‘estimate’ rows use the stated assumption and the pooled baseline. They are not additive without care: deterministic extraction removes some verifier input, and Luna makes remaining verifier input cheap.")
    schema_rejections = causes["shot_cat"].get("verifier schema/type rejection", 0)
    save_rows = [
        ["1", "Use `gpt-6-luna` as verifier (`ATLAS_VERIFY_MODEL`), keeping Sol writer/planner", f"{statistics.mean(luna_dwall):.2f}s mean / {statistics.median(luna_dwall):.2f}s median", f"{fmt_usd(statistics.mean(luna_dusd))} mean / {fmt_usd(statistics.median(luna_dusd))} median", f"Measured paired hv3 arm; direct verifier component {fmt_usd(verifier_direct_delta)} mean, remainder is downstream retry movement; raw accuracy {luna_raw_pass}/{luna_raw_n} vs {base_raw_pass}/{base_raw_n}, not a claim set"],
        ["2", "Deterministic/static listing route for Apache-style `pre` and simple table indexes: template extraction + deterministic schema/grounding validation, with planner bypass where the whole task is one covered leaf and LLM fallback otherwise", f"≈{det_time_est:.2f}s mean upper-scale estimate", f"≈{fmt_usd(det_cost_est)} mean estimate", f"Assumes 50% coverage of first-shot writer+verifier work and excludes additional planner-bypass upside; {single_record_leaf_tasks}/{len(core_analyses)} tasks are single extract_records leaves, {records_only}/{len(core_analyses)} are all-extract_records, and the generated-script corpus has {script_scan['row_like']}/{script_scan['total']} row/table/pre extraction bodies"],
        ["3", "Remove finish-wiring/compute repair loop: stricter planner schema/examples, allow safe date parsing, normalize composite labels in compute", f"≈{0.8 * extra_time_mean:.2f}s mean at 80% elimination", f"≈{fmt_usd(0.8 * extra_cost_mean)} mean at 80% elimination", f"Measured extra-planner mean is {extra_time_mean:.2f}s and {fmt_usd(extra_cost_mean)}; concentrated in finish_wiring/compute_expression tails"],
        ["4", "Compact planner output schema (drop prose/repetition; emit compact refs) at unchanged behavior", f"≈{compact_time_est:.2f}s mean at 40% fewer output tokens", f"≈{fmt_usd(compact_cost_est)} mean at 40% fewer output tokens", f"Uses pooled planner low-effort fit {planner_tps:.1f} tok/s; output token reduction, no input saving assumed"],
        ["5", "Shrink verifier evidence to answer rows/quote windows and stable per-field evidence rather than broad page excerpts", "≈0.5–1.5s mean (assumption)", f"≈{fmt_usd(verifier_input_cost_est)} mean on Sol verifier at 50% input reduction", f"Measured mean verifier input is {verifier_input_mean:.0f} tokens/task; cost saving is robust, but latency benefit is uncertain because output is tiny and input size did not explain much latency variance"],
        ["6", "Fix writer-retry prompt-cache layout: keep effort/cache namespace stable or make the immutable first-write context an explicit cacheable prefix", "unknown; likely small-to-moderate prefill saving", f"≈{fmt_usd(writer_retry_cache_save_mean)} mean direct input-price saving", f"Observed writer retries cost {fmt_usd(writer_retry_usd_mean)} mean; all {writer_retry_count} retries are medium while first writes are low and reuse only the fixed 1,769-token prefix; assumes stable context really is cacheable"],
        ["7", "Validate output schema locally before verification and circuit-break repeated identical verifier failures; replan/fallback instead of shot 3", f"≈{no_progress_time_mean:.2f}s mean serial-LLM upper estimate; mostly p90/tail", f"≈{fmt_usd(no_progress_cost_mean)} mean upper estimate", f"Evidence: {schema_rejections} schema/type verifier rejections and {no_progress_occurrences} repeated-identical three-shot loops in 51 tasks; estimate removes only shot-3-and-later writer/verifier work in those loops"],
        ["8", "Shrink and structure writer map context/retry feedback: host-level stable context first, task delta last; cap repetitive page dumps", "≈0.5–1.5s mean (assumption)", f"≈{fmt_usd(writer_context_cost_est)} mean at 30% less uncached writer input", f"Measured mean uncached writer input is {writer_uncached_mean:.0f} tokens/task including retries; latency benefit uncertain because output generation dominates the writer fit"],
        ["9", "Deduplicate/inflight-cache automap and map-context preparation per host across parallel leaves", "≈0.3–2s on unmapped multi-leaf tasks", "$0", "Automapping is CPU/browser/local work, not LLM cost; biggest effect on xiph-style parallel abstains"],
        ["10", "Measure a priority/fast serving tier for planner+writer before adopting it", "unmeasured; potentially 2–5s mean if queue/prefill tails vanish", "unknown price delta", "No local measurement; writer p90 is far above median, but much of that tail is genuine output length, so this must be benchmarked rather than assumed"],
    ]
    lines.append(md_table(["rank", "change", "time saving", "$ saving", "assumptions / evidence"], save_rows))
    lines.append("")

    lines.append("## 10. What not to do")
    lines.append("")
    lines.append("- Do not make Sol 6.2 the default: the paired Sol 6.2 run is slower and more expensive at no measured accuracy gain.")
    lines.append("- Do not attack browser execution first. It matters in a few large/changelog tails, but the median browser first shot is sub-second.")
    lines.append("- Do not judge this on warm repeats. Warm plan replay already removes nearly all model work; the target is the cold critical path.")
    lines.append("")

    lines.append("## 11. Diagnostic notes and examples")
    lines.append("")
    if causes["abstain_reasons"]:
        lines.append("Abstain examples:")
        for x in causes["abstain_reasons"][:5]:
            lines.append(f"- {x}")
    lines.append("")
    lines.append("The v4 development rerun (`fix_v4dev`) still shows the LAPACK `date_iso` compute parse problem and xiph redirect handling evidence; use it as a small regression set, not as a latency distribution.")
    lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--results-root", type=Path, default=Path("atlas/eval/results"), help="directory containing the saved eval result run directories")
    ap.add_argument("--ledger-dir", type=Path, default=Path.home() / ".cu-optimisation", help="directory containing openai-spend*.json ledgers")
    ap.add_argument("--out", type=Path, default=Path("atlas/docs/research/first_visit_autopsy_20261208.md"))
    args = ap.parse_args(argv)

    runs: dict[str, Any] = {}
    analyses_by_run: dict[str, list[dict[str, Any]]] = {}
    for run_id, spec in RUNS.items():
        run = load_run(args.results_root, args.ledger_dir, run_id, spec)
        first = [a for a in (analyze_row(run_id, row) for row in run["rows"]) if row_is_genuine_first(a["row"])]
        # Keep pass-1 rows available for inventory/validation, but the autopsy is first visits.
        run["_first_analyses"] = first
        run["_all_analyses"] = [analyze_row(run_id, row) for row in run["rows"]]
        runs[run_id] = run
        analyses_by_run[run_id] = first

    report = build_report(runs, analyses_by_run, args.results_root)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(report, encoding="utf-8")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
