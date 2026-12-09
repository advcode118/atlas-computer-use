#!/usr/bin/env python3
"""Offline cold-pass cost/latency breakdown for the v6 Compass A/B artifacts.

The tool reads only saved eval JSONL rows and spend ledgers. It makes no network or
model calls. Ledger assignment uses the harness's sequential task order and validates
planner/leaf call counts and per-row USD before any numbers are emitted.
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import math
import statistics
from pathlib import Path
from typing import Any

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


def parse_ts(value: Any) -> float:
    text = str(value).strip()
    if text.endswith("Z"):
        return dt.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    parsed = dt.datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.timestamp()


def pctile_nearest(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, int(math.ceil(q * len(ordered))) - 1))]


def stat_row(values: list[float], total: float = 0.0) -> dict[str, float]:
    vals = [float(v) for v in values]
    total_values = sum(vals)
    return {
        "n": len(vals),
        "sum": total_values,
        "mean": total_values / len(vals) if vals else 0.0,
        "median": statistics.median(vals) if vals else 0.0,
        "p90": pctile_nearest(vals, 0.9),
        "share": total_values / total if total else 0.0,
    }


def clip_interval(start: float, end: float, lo: float, hi: float) -> tuple[float, float] | None:
    a, b = max(start, lo), min(end, hi)
    return (a, b) if b > a else None


def sweep_stage_time(intervals: list[tuple[float, float, str]]) -> dict[str, float]:
    """Collapse overlapping leaf intervals into one deterministic critical-path stage."""
    points = sorted({point for a, b, _stage in intervals for point in (a, b)})
    out: dict[str, float] = collections.defaultdict(float)
    for a, b in zip(points, points[1:]):
        if b <= a:
            continue
        active = [stage for x, y, stage in intervals if x < b and y > a]
        if active:
            out[max(active, key=lambda stage: PRIORITY.get(stage, 0))] += b - a
    return dict(out)


def call_kind(call: dict[str, Any]) -> str:
    tag = str(call.get("tag") or "")
    if tag.startswith("plan:"):
        return "planner"
    if tag.startswith("script:"):
        return "writer"
    if tag.startswith("verify:"):
        return "verifier"
    if tag.startswith("match:"):
        return "matcher"
    return "other"


def call_leaf(call: dict[str, Any]) -> str:
    tag = str(call.get("tag") or "")
    return tag.split(":", 1)[1] if ":" in tag else ""


def scaled_first_extra(total: float, calls: list[dict[str, Any]]) -> tuple[float, float]:
    """Split exact aggregate write/verify time into first/retry by ledger latency proportions."""
    if total <= 0 or not calls:
        return 0.0, 0.0
    latencies = [float(c.get("latency") or 0.0) for c in calls]
    latency_sum = sum(latencies)
    if latency_sum <= 0:
        return (total, 0.0) if len(calls) == 1 else (0.0, total)
    first = total * latencies[0] / latency_sum
    return first, max(0.0, total - first)


def classify_shot_error(error: str) -> str:
    low = error.casefold()
    if "verifier:" in low:
        if "must be a list/array" in low or ("must be a" in low and "got str" in low):
            return "verifier schema/type"
        if "does not show" in low or "cannot be verified" in low or "cannot verify" in low or "not shown" in low:
            return "verifier missing evidence"
        return "verifier wrong value/scope"
    if "script error:" in low:
        return "script/runtime"
    if "grounding" in low or "not grounded" in low or "not grounded verbatim" in low:
        return "grounding/provenance"
    if "field '" in low or "list field" in low or "output contract" in low:
        return "output contract/local schema"
    if "guard:" in low:
        return "guard"
    if "external block" in low or "http " in low:
        return "external/site"
    return "other"


def load_rows(jsonl_path: Path, ledger_path: Path) -> tuple[list[dict[str, Any]], list[str]]:
    starts: list[dict[str, Any]] = []
    results: dict[tuple[str, int], dict[str, Any]] = {}
    with jsonl_path.open(encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("row_type") == "task_started":
                starts.append(row)
            elif "wall_s" in row:
                results[(str(row["task_id"]), int(row["pass_index"]))] = row

    raw_calls = json.loads(ledger_path.read_text(encoding="utf-8")).get("calls") or []
    calls: list[dict[str, Any]] = []
    for ordinal, call in enumerate(raw_calls):
        # Whole-second ledger timestamps are completion times; +0.5 is the unbiased point estimate.
        end = parse_ts(call["ts"]) + (0.0 if "." in str(call["ts"]) else 0.5)
        latency = float(call.get("latency_s") or 0.0)
        calls.append({
            **call,
            "ordinal": ordinal,
            "kind": call_kind(call),
            "leaf_id": call_leaf(call),
            "latency": latency,
            "end_est": end,
            "start_est": end - latency,
        })

    rows: list[dict[str, Any]] = []
    validation: list[str] = []
    pos = 0
    for started in starts:
        key = (str(started["task_id"]), int(started["pass_index"]))
        if key not in results:
            validation.append(f"missing result row for {key}")
            continue
        row = dict(results[key])
        expected = int(row.get("compass_llm_calls") or 0) + int(row.get("leaf_llm_calls") or 0)
        segment = calls[pos:pos + expected]
        pos += expected
        row["_calls"] = segment
        row["_start_epoch"] = parse_ts(started["started_at"])
        planner_count = sum(1 for call in segment if call["kind"] == "planner")
        leaf_count = sum(1 for call in segment if call["kind"] in {"writer", "verifier", "matcher"})
        if planner_count != int(row.get("compass_llm_calls") or 0) or leaf_count != int(row.get("leaf_llm_calls") or 0):
            validation.append(
                f"call type mismatch for {key}: planner {planner_count}/{row.get('compass_llm_calls')}, "
                f"leaf {leaf_count}/{row.get('leaf_llm_calls')}"
            )
        ledger_usd = sum(float(call.get("usd") or 0.0) for call in segment)
        if abs(ledger_usd - float(row.get("usd") or 0.0)) > 5e-6:
            validation.append(f"cost mismatch for {key}: ledger {ledger_usd:.6f}, row {float(row.get('usd') or 0.0):.6f}")
        rows.append(row)
    if pos != len(calls):
        validation.append(f"contiguous assignment consumed {pos}/{len(calls)} ledger calls")
    return rows, validation


def analyze_row(row: dict[str, Any]) -> dict[str, Any]:
    start = float(row["_start_epoch"])
    end = start + float(row.get("wall_s") or 0.0)
    planners = [call for call in row["_calls"] if call["kind"] == "planner"]
    writers: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    verifiers: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for call in row["_calls"]:
        if call["kind"] == "writer" and call.get("leaf_id"):
            writers[str(call["leaf_id"])].append(call)
        elif call["kind"] == "verifier" and call.get("leaf_id"):
            verifiers[str(call["leaf_id"])].append(call)

    intervals: list[tuple[float, float, str]] = []
    for index, call in enumerate(planners):
        clipped = clip_interval(float(call["start_est"]), float(call["end_est"]), start, end)
        if clipped:
            intervals.append((*clipped, "planner_initial" if index == 0 else "planner_extra"))

    leaves: list[dict[str, Any]] = []
    shot_errors: list[tuple[str, str, str]] = []
    for trace in (row.get("run_output") or {}).get("traces") or []:
        action_type = trace.get("action_type")
        if action_type in {"compute", "finish", "inspect_site", "abstain"}:
            phase_end = float(trace.get("started_at") or end)
            phase_start = phase_end - float(trace.get("latency_s") or 0.0)
            clipped = clip_interval(phase_start, phase_end, start, end)
            if clipped:
                intervals.append((*clipped, "compute_finish"))
        if action_type != "run_step":
            continue

        action_id = str(trace.get("action_id") or "")
        receipt = trace.get("receipt") or {}
        timing = (receipt.get("raw_contract") or {}).get("timing_s") or {}
        leaf_end = float(trace.get("started_at") or end)
        leaf_latency = float(trace.get("latency_s") or receipt.get("latency_s") or 0.0)
        leaf_start = leaf_end - leaf_latency
        writer_calls = writers.get(action_id, [])
        verifier_calls = verifiers.get(action_id, [])
        write_total = sum(float(timing.get(key) or 0.0) for key in ("write_llm", "write_llm_bg", "write_wait"))
        verify_total = float(timing.get("verify_llm") or 0.0)
        browser_total = float(timing.get("exec") or 0.0)
        prep_total = sum(float(timing.get(key) or 0.0) for key in ("intent_lookup", "automap", "reuse_lookup", "map_context", "det_listing"))
        other_total = sum(float(timing.get(key) or 0.0) for key in ("store", "other"))
        writer_first, writer_retry = scaled_first_extra(write_total, writer_calls)
        verifier_first, verifier_retry = scaled_first_extra(verify_total, verifier_calls)
        shot_count = max(1, len(writer_calls))
        browser_first = browser_total / shot_count
        browser_retry = max(0.0, browser_total - browser_first)

        cursor = leaf_start
        phases = [
            ("leaf_prep", prep_total),
            ("writer_first", writer_first),
            ("browser_first", browser_first),
            ("verifier_first", verifier_first),
            ("writer_retry", writer_retry),
            ("browser_retry", browser_retry),
            ("verifier_retry", verifier_retry),
            ("leaf_other", other_total),
        ]
        for stage, duration in phases:
            if duration > 0:
                clipped = clip_interval(cursor, cursor + duration, start, end)
                if clipped:
                    intervals.append((*clipped, stage))
            cursor += max(0.0, duration)

        leaf_errors: list[tuple[str, str]] = []
        for error in receipt.get("errors") or []:
            if str(error).startswith("shot "):
                category = classify_shot_error(str(error))
                leaf_errors.append((category, str(error)))
                shot_errors.append((category, action_id, str(error)))
        leaves.append({
            "action_id": action_id,
            "status": trace.get("status"),
            "latency_s": leaf_latency,
            "start_offset_s": leaf_start - start,
            "end_offset_s": leaf_end - start,
            "timing": timing,
            "writer_calls": len(writer_calls),
            "verifier_calls": len(verifier_calls),
            "writer_usd": sum(float(c.get("usd") or 0.0) for c in writer_calls),
            "verifier_usd": sum(float(c.get("usd") or 0.0) for c in verifier_calls),
            "errors": leaf_errors,
        })

    detail = sweep_stage_time(intervals)
    wall_stage = {stage: 0.0 for stage in STAGES}
    for stage, value in detail.items():
        if stage in RETRY_STAGES:
            wall_stage["retry_extra_shots"] += value
        elif stage in wall_stage:
            wall_stage[stage] += value
    covered = sum(wall_stage.values())
    wall = float(row.get("wall_s") or 0.0)
    wall_stage["idle_overhead"] = max(0.0, wall - covered)

    cost_stage = {
        "planner_initial": 0.0,
        "planner_extra": 0.0,
        "writer_first": 0.0,
        "writer_retry": 0.0,
        "verifier_first": 0.0,
        "verifier_retry": 0.0,
        "matcher": 0.0,
    }
    for index, call in enumerate(planners):
        cost_stage["planner_initial" if index == 0 else "planner_extra"] += float(call.get("usd") or 0.0)
    for group in writers.values():
        for index, call in enumerate(group):
            cost_stage["writer_first" if index == 0 else "writer_retry"] += float(call.get("usd") or 0.0)
    for group in verifiers.values():
        for index, call in enumerate(group):
            cost_stage["verifier_first" if index == 0 else "verifier_retry"] += float(call.get("usd") or 0.0)
    cost_stage["matcher"] = sum(float(c.get("usd") or 0.0) for c in row["_calls"] if c["kind"] == "matcher")

    return {
        "row": row,
        "wall_stage": wall_stage,
        "wall_detail": detail,
        "coverage": covered / wall if wall > 0 else 1.0,
        "cost_stage": cost_stage,
        "leaves": leaves,
        "shot_errors": shot_errors,
        "planner_calls": planners,
    }


def aggregate(analyses: list[dict[str, Any]]) -> dict[str, Any]:
    rows = [analysis["row"] for analysis in analyses]
    total_wall = sum(float(row.get("wall_s") or 0.0) for row in rows)
    total_usd = sum(float(row.get("usd") or 0.0) for row in rows)
    wall_table = {
        stage: stat_row([analysis["wall_stage"].get(stage, 0.0) for analysis in analyses], total_wall)
        for stage in STAGES
    }
    detail_stages = sorted({stage for analysis in analyses for stage in analysis["wall_detail"]})
    wall_detail_table = {
        stage: stat_row([analysis["wall_detail"].get(stage, 0.0) for analysis in analyses], total_wall)
        for stage in detail_stages
    }
    cost_stage_names = ["planner_initial", "writer_first", "verifier_first", "writer_retry", "verifier_retry", "planner_extra", "matcher"]
    cost_table = {
        stage: stat_row([analysis["cost_stage"].get(stage, 0.0) for analysis in analyses], total_usd)
        for stage in cost_stage_names
    }
    error_counts = collections.Counter(
        category for analysis in analyses for category, _leaf, _error in analysis["shot_errors"]
    )
    status_counts = collections.Counter(str(row.get("status")) for row in rows)
    return {
        "n": len(rows),
        "wall": stat_row([float(row.get("wall_s") or 0.0) for row in rows]),
        "usd": stat_row([float(row.get("usd") or 0.0) for row in rows]),
        "passed": sum(1 for row in rows if row.get("passed")),
        "status_counts": dict(status_counts),
        "coverage_median": statistics.median(analysis["coverage"] for analysis in analyses) if analyses else 0.0,
        "coverage_mean": statistics.mean(analysis["coverage"] for analysis in analyses) if analyses else 0.0,
        "wall_table": wall_table,
        "wall_detail_table": wall_detail_table,
        "cost_table": cost_table,
        "extra_planner_calls": sum(max(0, len(analysis["planner_calls"]) - 1) for analysis in analyses),
        "writer_first_calls": sum(1 for analysis in analyses for leaf in analysis["leaves"] if leaf["writer_calls"]),
        "writer_extra_calls": sum(max(0, leaf["writer_calls"] - 1) for analysis in analyses for leaf in analysis["leaves"]),
        "verifier_first_calls": sum(1 for analysis in analyses for leaf in analysis["leaves"] if leaf["verifier_calls"]),
        "verifier_extra_calls": sum(max(0, leaf["verifier_calls"] - 1) for analysis in analyses for leaf in analysis["leaves"]),
        "retried_leaves": sum(
            1 for analysis in analyses for leaf in analysis["leaves"]
            if max(leaf["writer_calls"], leaf["verifier_calls"]) > 1
        ),
        "total_leaves": sum(len(analysis["leaves"]) for analysis in analyses),
        "error_counts": dict(error_counts),
    }


def analyze(jsonl_path: Path, ledger_path: Path, *, pass_index: int = 0) -> dict[str, Any]:
    rows, validation = load_rows(jsonl_path, ledger_path)
    selected = [row for row in rows if int(row.get("pass_index") or 0) == pass_index]
    analyses = [analyze_row(row) for row in selected]
    return {
        "summary": aggregate(analyses),
        "validation": validation,
        "tasks": [
            {
                "task_id": analysis["row"]["task_id"],
                "status": analysis["row"].get("status"),
                "passed": bool(analysis["row"].get("passed")),
                "wall_s": float(analysis["row"].get("wall_s") or 0.0),
                "usd": float(analysis["row"].get("usd") or 0.0),
                "wall_stage": analysis["wall_stage"],
                "wall_detail": analysis["wall_detail"],
                "cost_stage": analysis["cost_stage"],
                "coverage": analysis["coverage"],
                "leaves": analysis["leaves"],
                "shot_errors": analysis["shot_errors"],
                "planner_calls": len(analysis["planner_calls"]),
            }
            for analysis in analyses
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("jsonl", type=Path)
    parser.add_argument("ledger", type=Path)
    parser.add_argument("--pass-index", type=int, default=0)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    result = analyze(args.jsonl, args.ledger, pass_index=args.pass_index)
    text = json.dumps(result, indent=2, sort_keys=True)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    return 1 if result["validation"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
