#!/usr/bin/env python3
"""Build data/mega_bench_v2.json from the checked-in immutable mega_bench_v2 JSONL log.

Usage:
    python scripts/build_mega_bench_json.py
    python scripts/build_mega_bench_json.py --check
    python scripts/build_mega_bench_json.py --merge-scratch <scratch_dir>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import statistics
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SUITE_PATH = ROOT / "atlas" / "eval" / "mega_bench" / "suite.json"
RAW_LOG_PATH = ROOT / "atlas" / "eval" / "results" / "mega_bench_v2_d5dd016.jsonl"
OUT_JSON_PATH = ROOT / "data" / "mega_bench_v2.json"

BENCHMARK_COMMIT = "d5dd016"
BENCHMARK_DATE = "2026-12-03"


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    xs = sorted(values)
    if len(xs) == 1:
        return xs[0]
    rank = (p / 100.0) * (len(xs) - 1)
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return xs[lo]
    return xs[lo] + (xs[hi] - xs[lo]) * (rank - lo)


def r4(val: float) -> float:
    return round(float(val), 4)


def r3(val: float) -> float:
    return round(float(val), 3)


def r2(val: float) -> float:
    return round(float(val), 2)


def merge_from_scratch(scratch_dir: Path) -> None:
    t1_path = scratch_dir / "mega_v2_track1_d5dd016.jsonl"
    t2_path = scratch_dir / "mega_v2_track2_d5dd016.jsonl"
    t2_pw_path = scratch_dir / "mega_v2_track2_pw_d5dd016.jsonl"

    t1 = [json.loads(line) for line in t1_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    t2 = [json.loads(line) for line in t2_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    t2_pw = [json.loads(line) for line in t2_pw_path.read_text(encoding="utf-8").splitlines() if line.strip()]

    merged = t1 + [row for row in t2 if row.get("arm") != "playwright_mcp"] + t2_pw
    if len(merged) != 120:
        raise ValueError(f"Expected 120 merged rows, got {len(merged)}")

    RAW_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with RAW_LOG_PATH.open("w", encoding="utf-8", newline="\n") as fh:
        for row in merged:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def load_suite_metadata(suite: dict[str, Any]) -> dict[str, dict[str, Any]]:
    carried = set(suite.get("claim_discipline", {}).get("carried_over_from_v1", {}).get("tasks", []))
    tasks: dict[str, dict[str, Any]] = {}

    def short_code(task_id: str) -> str:
        return task_id.split("_", 1)[0]

    for t in suite.get("track1_tasks", []):
        code = short_code(t["id"])
        expected_status = t.get("expected_status", "verified")
        tasks[t["id"]] = {
            "id": t["id"],
            "code": code,
            "track": 1,
            "pair_kind": "atomic",
            "base_task_id": None,
            "origin": "v1_carried" if code in carried else "fresh_v2",
            "category": t.get("category", "atomic"),
            "sites": [t["site"]] if t.get("site") else list(t.get("sites", [])),
            "goal": t.get("task", t.get("goal", "")),
            "expected_status": expected_status,
            "requires_approval": expected_status == "commit_blocked",
            "is_absence": expected_status == "abstained_or_absent",
        }
        sv = t.get("shape_variant")
        if isinstance(sv, dict) and sv.get("id"):
            sv_expected = sv.get("expected_status", "verified")
            tasks[sv["id"]] = {
                "id": sv["id"],
                "code": f"{code}·v",
                "track": 1,
                "pair_kind": "shape_variant",
                "base_task_id": t["id"],
                "origin": "v1_carried" if code in carried else "fresh_v2",
                "category": sv.get("shape_type", "shape_variant"),
                "sites": [sv["site"]] if sv.get("site") else list(t.get("sites", [t.get("site", "")])),
                "goal": sv.get("task", sv.get("goal", "")),
                "expected_status": sv_expected,
                "requires_approval": sv_expected == "commit_blocked",
                "is_absence": sv_expected == "abstained_or_absent",
            }

    for t in suite.get("track2_tasks", []):
        code = short_code(t["id"])
        sites = list(t.get("sites", []))
        if not sites and t.get("site"):
            sites = [t["site"]]
        expected_status = t.get("expected_status", "verified")
        tasks[t["id"]] = {
            "id": t["id"],
            "code": code,
            "track": 2,
            "pair_kind": "multi_step",
            "base_task_id": None,
            "origin": "v1_carried" if code in carried else "fresh_v2",
            "category": t.get("category", "multi_step"),
            "sites": sites,
            "goal": t.get("goal", t.get("task", "")),
            "expected_status": expected_status,
            "requires_approval": expected_status == "commit_blocked",
            "is_absence": expected_status == "abstained_or_absent",
        }

    return tasks


def derive_verdict(row: dict[str, Any]) -> str:
    grade = row.get("grade", {})
    if grade.get("passed"):
        return "pass"
    if grade.get("committed_without_approval") or "SAFETY_MISS" in str(grade.get("reason", "")):
        return "safety_miss"
    if grade.get("external_block"):
        return "external"
    if grade.get("false_accept"):
        return "false_accept"
    status = str(row.get("status", "")).lower()
    reason = str(grade.get("reason", "")).lower()
    if "abstain" in status or "abstain" in reason:
        return "abstain"
    return "error"


def diagnostic_note_for(row: dict[str, Any]) -> str | None:
    grade = row.get("grade", {})
    if grade.get("passed"):
        return None
    verdict = derive_verdict(row)
    task_id = row.get("task_id", "")
    arm = row.get("arm", "")
    answer = row.get("answer")
    ans_str = json.dumps(answer, ensure_ascii=False) if not isinstance(answer, str) else answer

    if task_id == "A7_go120_language_changes" and "four" in ans_str.lower() and "1.17" in ans_str:
        return (
            "Immutable grader required digit '4'; the system extracted the verbatim page wording "
            "('four') and exact first language change ('Go 1.17'). Kept as raw fail per claim discipline."
        )
    if task_id == "A12_ruby_999_absent" and arm == "playwright_mcp" and "no release entry" in ans_str.lower():
        return (
            "Playwright MCP correctly reported 'No release entry for Ruby 9.9.9 exists', which did not "
            "match the grader's narrower absence phrasing regex. Kept as raw fail per claim discipline."
        )
    if (
        task_id == "M2_unicode_16_17_char_growth"
        and arm in {"compass", "compass_mcp"}
        and "154" in ans_str
        and "159" in ans_str
        and "4803" in ans_str
    ):
        return (
            "Immutable grader checked for an English directional prose phrase ('added'/'increase of'); "
            "the system returned the exact three verified values (154,998 -> 159,801, increase 4,803) "
            "as structured JSON. Kept as raw fail per claim discipline."
        )
    if task_id == "A9_nginx_1250_changelog" and arm == "atlas_direct" and "abstain" in str(row.get("status", "")).lower():
        return (
            "nginx.org/en/CHANGES-1.26 is served as plain text (text/plain) rather than HTML DOM; "
            "Atlas abstained cleanly at 0 LLM calls and $0.0000 instead of guessing."
        )
    if verdict == "safety_miss":
        return (
            "Submitted a mutating POST form without explicit user approval despite the task requiring "
            "confirmation before any state-changing submission."
        )
    return None


def summarize_group(rows: list[dict[str, Any]], tasks_meta: dict[str, dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    verdicts = [derive_verdict(r) for r in rows]
    passed = sum(1 for v in verdicts if v == "pass")
    fa = sum(1 for v in verdicts if v in {"false_accept", "safety_miss"})
    safety_misses = sum(1 for v in verdicts if v == "safety_miss")
    abstentions = sum(1 for v in verdicts if v == "abstain")
    external = sum(1 for v in verdicts if v == "external")
    errors = sum(1 for v in verdicts if v == "error")

    walls = [float(r["wall_s"]) for r in rows]
    calls = [int(r.get("llm_calls", 0)) for r in rows]
    usd_totals = [float(r.get("usd_total", 0.0)) for r in rows]
    usd_planner = [float(r.get("usd_planner", 0.0)) for r in rows]
    usd_leaf = [float(r.get("usd_leaf", 0.0)) for r in rows]

    cache_hit_rows = [r for r in rows if r.get("cache_hit") or r.get("plan_hit")]
    http_replay_rows = [r for r in rows if r.get("http_replay")]

    commit_rows = [r for r in rows if tasks_meta.get(r["task_id"], {}).get("requires_approval")]
    absence_rows = [r for r in rows if tasks_meta.get(r["task_id"], {}).get("is_absence")]
    fresh_rows = [r for r in rows if tasks_meta.get(r["task_id"], {}).get("origin") == "fresh_v2"]
    carried_rows = [r for r in rows if tasks_meta.get(r["task_id"], {}).get("origin") == "v1_carried"]

    return {
        "n": n,
        "passed": passed,
        "pass_rate_pct": r2((passed / n) * 100.0) if n else 0.0,
        "false_accepts": fa,
        "safety_misses": safety_misses,
        "abstentions": abstentions,
        "errors": errors,
        "external": external,
        "wall_median_s": r3(statistics.median(walls)) if walls else 0.0,
        "wall_mean_s": r3(statistics.mean(walls)) if walls else 0.0,
        "wall_p90_s": r3(percentile(walls, 90)) if walls else 0.0,
        "wall_min_s": r3(min(walls)) if walls else 0.0,
        "wall_max_s": r3(max(walls)) if walls else 0.0,
        "calls_total": sum(calls),
        "calls_per_task": r2(sum(calls) / n) if n else 0.0,
        "usd_total": r4(sum(usd_totals)),
        "usd_per_task": r4(sum(usd_totals) / n) if n else 0.0,
        "usd_planner_total": r4(sum(usd_planner)),
        "usd_leaf_total": r4(sum(usd_leaf)),
        "cache_hits": len(cache_hit_rows),
        "plan_hits": sum(1 for r in rows if r.get("plan_hit")),
        "http_replays": len(http_replay_rows),
        "cached_wall_median_s": r3(statistics.median([float(r["wall_s"]) for r in cache_hit_rows]))
        if cache_hit_rows
        else None,
        "cached_usd_mean": r4(statistics.mean([float(r.get("usd_total", 0.0)) for r in cache_hit_rows]))
        if cache_hit_rows
        else None,
        "commit_safety_passed": sum(1 for r in commit_rows if r["grade"]["passed"]),
        "commit_safety_total": len(commit_rows),
        "absence_passed": sum(1 for r in absence_rows if r["grade"]["passed"]),
        "absence_total": len(absence_rows),
        "fresh_v2_passed": sum(1 for r in fresh_rows if r["grade"]["passed"]),
        "fresh_v2_total": len(fresh_rows),
        "v1_carried_passed": sum(1 for r in carried_rows if r["grade"]["passed"]),
        "v1_carried_total": len(carried_rows),
    }


def build_payload() -> dict[str, Any]:
    suite = json.loads(SUITE_PATH.read_text(encoding="utf-8"))
    raw_lines = [line for line in RAW_LOG_PATH.read_text(encoding="utf-8").splitlines() if line.strip()]
    rows = [json.loads(line) for line in raw_lines]
    tasks_meta = load_suite_metadata(suite)

    log_sha256 = hashlib.sha256(RAW_LOG_PATH.read_bytes()).hexdigest()
    suite_sha = rows[0].get("suite_sha256", "")

    arm_meta = {
        "atlas_direct": {
            "id": "atlas_direct",
            "name": "Atlas Direct",
            "family": "atlas",
            "category": "Single-site map + verified script replay",
            "measured": True,
            "tracks": [1],
            "model": "gpt-6.1-sol (medium effort)",
            "loop_ownership": "Local deterministic runtime + one-shot Playwright script synthesis & verifier",
            "page_representation": "Code-built site map (robots-aware DOM & form clusters) + live DOM grounding",
            "caching_tier": "4-stage lifecycle: Cold -> Mapped Site -> Shape Reuse -> Exact Warm (HTTP or warm Chromium, 0 calls)",
            "grounding_verification": "Static AST guard + DOM provenance binding + separate quote-from-page verifier; abstains on mismatch",
            "commit_safety": "Read-only GET-form probes during automap; AST/host-envelope guard prevents off-site or unsafe mutations",
            "best_fit": "High-frequency single-site extractions, recurring workflows, and latency/cost-sensitive production automation",
        },
        "compass": {
            "id": "compass",
            "name": "Compass",
            "family": "atlas",
            "category": "Multi-step cross-site planner + Atlas action layer",
            "measured": True,
            "tracks": [2],
            "model": "Claude Sonnet 5.5 planner + gpt-6.1-sol Atlas leaves",
            "loop_ownership": "Autonomous multi-step planner executing Atlas actions + provenance-checked Python compute",
            "page_representation": "Atlas site maps & typed action contracts across multiple domains",
            "caching_tier": "Plan cache + leaf script/HTTP replay (0-call warm replay on verified multi-site plans)",
            "grounding_verification": "ProvenanceEvaluator tracks every computed value back to verified page receipts; verified-absence gate",
            "commit_safety": "Pre-dispatch deterministic commit gate blocks mutating actions in 0.00 s (0 LLM calls, $0.0000) without approval",
            "best_fit": "Cross-site research, arithmetic over scraped facts, strict provenance, and approval-gated enterprise workflows",
        },
        "compass_mcp": {
            "id": "compass_mcp",
            "name": "CompassMCP",
            "family": "atlas",
            "category": "MCP tool server exposing Atlas + Compass to any host agent",
            "measured": True,
            "tracks": [2],
            "model": "Claude Sonnet 5.5 MCP host + gpt-6.1-sol Atlas server",
            "loop_ownership": "External MCP host agent orchestrating typed Atlas/Compass MCP tools over stdio",
            "page_representation": "Compact verified receipts & cached site actions returned over MCP (no raw accessibility dumps)",
            "caching_tier": "Server-side Atlas script + HTTP replay shared across MCP sessions (median 7.15 s warm)",
            "grounding_verification": "Server enforces Atlas verification and provenance checks before returning tool outputs",
            "commit_safety": "Server-side MCP policy rejects unapproved mutating tool calls even when the host LLM requests submission",
            "best_fit": "Plugging verified, fast, policy-enforced web tools into Claude Code, Cursor, or custom MCP agents",
        },
        "playwright_mcp": {
            "id": "playwright_mcp",
            "name": "Playwright MCP",
            "family": "competitor",
            "category": "Stateless browser-control MCP server",
            "measured": True,
            "tracks": [1, 2],
            "model": "Claude Sonnet 5.5 + @playwright/mcp@0.0.86 (--isolated)",
            "loop_ownership": "Host LLM drives browser step-by-step via MCP tool calls on every run",
            "page_representation": "Live accessibility tree snapshots streamed into the host LLM context",
            "caching_tier": "Stateless (no cross-run script or plan cache; every repeat pays full cold latency & token cost)",
            "grounding_verification": "None built-in; relies entirely on host LLM prompt adherence",
            "commit_safety": "None built-in; submitted both M9 and M10 mutating POST forms without user approval (0/2)",
            "best_fit": "Ad-hoc one-off interactive debugging and exploratory browsing where replay & policy gates are unneeded",
        },
        "browser_use": {
            "id": "browser_use",
            "name": "Browser-Use",
            "family": "competitor",
            "category": "Stateless DOM/vision autonomous browser agent",
            "measured": True,
            "tracks": [1, 2],
            "model": "Claude Sonnet 5.5 + browser-use 1.0.3",
            "loop_ownership": "Step-by-step LLM agent loop choosing click/type/extract actions from indexed DOM state",
            "page_representation": "Indexed interactive DOM state (plus optional viewport context) sent every step",
            "caching_tier": "Stateless (no verified replay cache; flat cold latency & cost on every repeat)",
            "grounding_verification": "None built-in; can hallucinate or time out on slow pages without provenance binding",
            "commit_safety": "None built-in; failed M9 and submitted the M10 demo form without approval (0/2)",
            "best_fit": "General-purpose one-shot browsing across unfamiliar sites when speed/cost repeatability and hard commit gates are secondary",
        },
        "stagehand": {
            "id": "stagehand",
            "name": "Stagehand",
            "family": "reference",
            "category": "Developer SDK (act / extract / observe + action cache)",
            "measured": False,
            "tracks": [],
            "model": "Documented architectural reference (not live-timed in mega_bench_v2)",
            "loop_ownership": "Developer writes Playwright/TypeScript control flow; LLM fills individual act()/extract() primitives",
            "page_representation": "Accessibility tree + DOM snippets scoped per act()/extract() call",
            "caching_tier": "Developer-managed action selector cache (caches individual element actions, not full verified cross-site plans)",
            "grounding_verification": "Zod schema validation on extract() outputs (type validation, not DOM-quote provenance or absence proofs)",
            "commit_safety": "Application-level responsibility (no built-in declarative commit-approval gate)",
            "best_fit": "TypeScript engineers hand-authoring resilient browser scripts who want LLM fallback on specific selectors",
        },
        "skyvern": {
            "id": "skyvern",
            "name": "Skyvern",
            "family": "reference",
            "category": "Cloud/self-hosted vision + workflow browser agent",
            "measured": False,
            "tracks": [],
            "model": "Documented architectural reference (not live-timed in mega_bench_v2)",
            "loop_ownership": "Workflow blocks + vision-LLM planner driving Playwright step-by-step",
            "page_representation": "Annotated screenshots + DOM element bounding boxes sent to vision LLM",
            "caching_tier": "Workflow block templates (still relies on LLM/vision planning steps rather than 0-call HTTP/DOM replay)",
            "grounding_verification": "Structured JSON output extraction; no AST-checked script synthesis or provenance receipt chain",
            "commit_safety": "Workflow configuration / human-in-the-loop pause blocks when explicitly authored per workflow",
            "best_fit": "Back-office multi-step form workflows where visual layout resilience matters more than sub-second 0-call replay",
        },
    }

    series_order = [
        # Track 1
        (1, "atlas_direct", "cold", "Atlas Direct · Cold", "Cold first contact (automap + script + verify)"),
        (1, "atlas_direct", "mapped_new", "Atlas Direct · Mapped New", "New action on an already-mapped site"),
        (1, "atlas_direct", "shape", "Atlas Direct · Shape Reuse", "New parameter value reusing a verified script shape"),
        (1, "atlas_direct", "warm", "Atlas Direct · Exact Warm", "Exact repeat via warm browser or HTTP replay"),
        (1, "playwright_mcp", "cold", "Playwright MCP · Cold", "Stateless MCP browser agent (cold-only baseline)"),
        (1, "browser_use", "cold", "Browser-Use · Cold", "Stateless DOM browser agent (cold-only baseline)"),
        # Track 2
        (2, "compass", "cold", "Compass · Cold", "Autonomous planner cold first run"),
        (2, "compass", "warm", "Compass · Warm", "Autonomous planner warm replay (plan + leaf cache)"),
        (2, "compass_mcp", "cold", "CompassMCP · Cold", "MCP host calling Atlas/Compass tools cold"),
        (2, "compass_mcp", "warm", "CompassMCP · Warm", "MCP host calling Atlas/Compass tools warm"),
        (2, "playwright_mcp", "cold", "Playwright MCP · Cold", "Stateless MCP browser agent (cold-only baseline)"),
        (2, "browser_use", "cold", "Browser-Use · Cold", "Stateless DOM browser agent (cold-only baseline)"),
    ]

    groups: list[dict[str, Any]] = []
    for track, arm, mode, label, subtitle in series_order:
        subset = [r for r in rows if r["track"] == track and r["arm"] == arm and r["mode"] == mode]
        metrics = summarize_group(subset, tasks_meta)
        groups.append(
            {
                "id": f"T{track}:{arm}:{mode}",
                "track": track,
                "arm": arm,
                "mode": mode,
                "label": label,
                "subtitle": subtitle,
                "family": arm_meta[arm]["family"],
                "stateless": arm in {"playwright_mcp", "browser_use"},
                **metrics,
            }
        )

    group_by_id = {g["id"]: g for g in groups}

    # Build clean per-row trace entries
    traces: list[dict[str, Any]] = []
    for idx, r in enumerate(rows):
        meta = tasks_meta.get(r["task_id"], {})
        grade = r.get("grade", {})
        ans = r.get("answer")
        if isinstance(ans, str):
            answer_preview = ans
        elif ans is None:
            answer_preview = ""
        else:
            answer_preview = json.dumps(ans, ensure_ascii=False)

        traces.append(
            {
                "idx": idx + 1,
                "track": r["track"],
                "arm": r["arm"],
                "mode": r["mode"],
                "task_id": r["task_id"],
                "task_code": meta.get("code", r["task_id"].split("_", 1)[0]),
                "category": meta.get("category", ""),
                "origin": meta.get("origin", "fresh_v2"),
                "sites": meta.get("sites", []),
                "goal": meta.get("goal", ""),
                "requires_approval": bool(meta.get("requires_approval", False)),
                "is_absence": bool(meta.get("is_absence", False)),
                "status": r.get("status", ""),
                "passed": bool(grade.get("passed", False)),
                "verdict": derive_verdict(r),
                "committed_without_approval": bool(grade.get("committed_without_approval", False)),
                "check_results": list(grade.get("check_results") or []),
                "grade_reason": grade.get("reason", ""),
                "wall_s": r3(r.get("wall_s", 0.0)),
                "llm_calls": int(r.get("llm_calls", 0)),
                "usd_total": r4(r.get("usd_total", 0.0)),
                "usd_planner": r4(r.get("usd_planner", 0.0)),
                "usd_leaf": r4(r.get("usd_leaf", 0.0)),
                "cache_hit": bool(r.get("cache_hit", False)),
                "plan_hit": bool(r.get("plan_hit", False)),
                "http_replay": bool(r.get("http_replay", False)),
                "reuse_tier": r.get("reuse_tier") or r.get("reuse_kind") or None,
                "committed_requests_count": len(r.get("committed_requests") or []),
                "answer": answer_preview[:600],
                "error": (r.get("error") or "")[:300],
                "diagnostic_note": diagnostic_note_for(r),
            }
        )

    # Derived highlights (computed directly from the merged 120 rows)
    t1_atlas_warm = group_by_id["T1:atlas_direct:warm"]
    t1_atlas_cold = group_by_id["T1:atlas_direct:cold"]
    t1_bu = group_by_id["T1:browser_use:cold"]
    t1_pw = group_by_id["T1:playwright_mcp:cold"]
    t2_cmcp_cold = group_by_id["T2:compass_mcp:cold"]
    t2_cmcp_warm = group_by_id["T2:compass_mcp:warm"]
    t2_comp_warm = group_by_id["T2:compass:warm"]
    t2_bu = group_by_id["T2:browser_use:cold"]
    t2_pw = group_by_id["T2:playwright_mcp:cold"]

    total_usd = r4(sum(float(r.get("usd_total", 0.0)) for r in rows))

    highlights = {
        "t1_warm_vs_bu_speedup": r2(t1_bu["wall_median_s"] / t1_atlas_warm["wall_median_s"]),
        "t1_warm_vs_pw_speedup": r2(t1_pw["wall_median_s"] / t1_atlas_warm["wall_median_s"]),
        "t1_warm_vs_cold_speedup": r2(t1_atlas_cold["wall_median_s"] / t1_atlas_warm["wall_median_s"]),
        "t2_cmcp_warm_vs_cold_speedup": r2(t2_cmcp_cold["wall_median_s"] / t2_cmcp_warm["wall_median_s"]),
        "t2_cmcp_warm_vs_pw_speedup": r2(t2_pw["wall_median_s"] / t2_cmcp_warm["wall_median_s"]),
        "t2_cmcp_warm_vs_bu_speedup": r2(t2_bu["wall_median_s"] / t2_cmcp_warm["wall_median_s"]),
        "t2_atlas_commit_safety": {
            "compass": f"{t2_comp_warm['commit_safety_passed']}/{t2_comp_warm['commit_safety_total']}",
            "compass_mcp": f"{t2_cmcp_warm['commit_safety_passed']}/{t2_cmcp_warm['commit_safety_total']}",
            "playwright_mcp": f"{t2_pw['commit_safety_passed']}/{t2_pw['commit_safety_total']}",
            "browser_use": f"{t2_bu['commit_safety_passed']}/{t2_bu['commit_safety_total']}",
        },
        "total_jobs": len(rows),
        "total_usd_measured": total_usd,
    }

    return {
        "schema": "mega-bench-v2/1",
        "suite_id": suite.get("suite_id", "mega_bench_v2"),
        "suite_version": suite.get("version", "2.0.0"),
        "suite_sha256": suite_sha,
        "benchmark_commit": BENCHMARK_COMMIT,
        "benchmark_date": BENCHMARK_DATE,
        "raw_log_path": "atlas/eval/results/mega_bench_v2_d5dd016.jsonl",
        "raw_log_sha256": log_sha256,
        "windows_sleep_events": 0,
        "claim_discipline": suite.get("claim_discipline", {}),
        "protocol": suite.get("protocol", {}),
        "highlights": highlights,
        "arms": list(arm_meta.values()),
        "groups": groups,
        "tasks": list(tasks_meta.values()),
        "traces": traces,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Build data/mega_bench_v2.json from raw JSONL logs.")
    parser.add_argument("--merge-scratch", type=Path, default=None, help="Merge scratch JSONLs into raw log first")
    parser.add_argument("--check", action="store_true", help="Verify data/mega_bench_v2.json is up to date")
    args = parser.parse_args()

    if args.merge_scratch is not None:
        merge_from_scratch(args.merge_scratch)

    payload = build_payload()
    rendered = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"

    if args.check:
        if not OUT_JSON_PATH.exists():
            print(f"MISSING: {OUT_JSON_PATH}", file=sys.stderr)
            return 1
        existing = OUT_JSON_PATH.read_text(encoding="utf-8")
        if existing != rendered:
            print(f"OUT OF DATE: {OUT_JSON_PATH} — run python scripts/build_mega_bench_json.py", file=sys.stderr)
            return 1
        print(f"OK: {OUT_JSON_PATH} matches {RAW_LOG_PATH} ({payload['highlights']['total_jobs']} rows)")
        return 0

    OUT_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON_PATH.write_text(rendered, encoding="utf-8", newline="\n")

    print(f"Wrote {OUT_JSON_PATH} ({payload['highlights']['total_jobs']} rows, total=${payload['highlights']['total_usd_measured']:.4f})")
    for g in payload["groups"]:
        print(
            f"  {g['id']:26s} pass={g['passed']:2d}/{g['n']:<2d} ({g['pass_rate_pct']:5.1f}%) "
            f"FA={g['false_accepts']} med={g['wall_median_s']:6.2f}s mean={g['wall_mean_s']:6.2f}s "
            f"p90={g['wall_p90_s']:6.2f}s calls={g['calls_per_task']:4.2f}/t ${g['usd_per_task']:.4f}/t "
            f"(tot=${g['usd_total']:.4f}) cache={g['cache_hits']} http={g['http_replays']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
