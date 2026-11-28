"""Five-gate Markdown scorecard for the pre-triager evaluation.

Read a results JSONL written by run_eval.py and report the pre-registered gates without
rewriting or re-interpreting the per-row grades.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import statistics
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent

GATE1_THRESHOLD = 0.85
GATE2_THRESHOLD = 0.01
GATE3_MEDIAN_S = 30.0
GATE3_P90_S = 60.0
GATE4_SHAPE_HIT_RATE = 0.70
GATE4_SHAPE_MEDIAN_S = 8.0
GATE4_EXACT_MEDIAN_S = 1.5
GATE5_THRESHOLD = 0.85
SHAPE_TIERS = {"shape", "shape_hit", "shape_reuse", "parameterized_shape", "slot_reuse", "template_reuse"}
EXACT_TIERS = {"exact", "exact_http", "exact_hit", "exact_repeat", "exact_replay", "replay", "cache_hit"}


def load_jsonl(path: str | Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def load_tasks(path: str | Path) -> list[dict[str, Any]]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(float(x) for x in values)
    return ordered[max(0, math.ceil(q * len(ordered)) - 1)]


def time_stats(rows: list[dict[str, Any]], key: str = "wall_s") -> dict[str, float | None]:
    values = [float(row[key]) for row in rows if row.get(key) is not None]
    if not values:
        return {"median": None, "mean": None, "p90": None}
    return {
        "median": round(statistics.median(values), 3),
        "mean": round(statistics.mean(values), 3),
        "p90": round(percentile(values, 0.9), 3),
    }


def fmt_seconds(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.2f}s"


def fmt_rate(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


def rate(rows: list[dict[str, Any]], predicate) -> float | None:
    if not rows:
        return None
    return sum(1 for row in rows if predicate(row)) / len(rows)


def passed(row: dict[str, Any]) -> bool:
    return row.get("passed") is True


def external(row: dict[str, Any]) -> bool:
    return row.get("external") is True or row.get("effect_class") == "external_commit"


def reuse_tier(row: dict[str, Any]) -> str:
    value = row.get("reuse_tier") or row.get("reuse") or row.get("path") or ""
    if isinstance(value, list):
        value = value[0] if value else ""
    return str(value).strip().casefold()


def shape_hit(row: dict[str, Any]) -> bool:
    return reuse_tier(row) in SHAPE_TIERS or row.get("shape_reuse") is True


def exact_hit(row: dict[str, Any]) -> bool:
    return reuse_tier(row) in EXACT_TIERS or row.get("exact_replay") is True


def gate1_leaf_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fresh leaf accuracy rows, deduplicated by exact task identity.

    Exact repeats are excluded because they exist to measure replay cost and would double-count
    the parent accuracy sample.  Composite workflows and external-commit policy probes are not
    leaf accuracy rows.  If an identical leaf task nevertheless appears in both the atomic and
    contract sections, only its first row enters the accuracy denominator.
    """
    selected = []
    seen = set()
    for row in rows:
        if row.get("group") not in {"atomic_first_visit", "shape_new_value", "contract_workflows"}:
            continue
        if row.get("kind") == "workflow" or external(row):
            continue
        key = (row.get("site"), row.get("start_url") or "", row.get("task") or row.get("task_id"))
        if key in seen:
            continue
        seen.add(key)
        selected.append(row)
    return selected


def first_contact_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The first atomic row for each site in result-file order.

    Rows are included even when mapping failed: excluding them would make the speed gate look
    better by dropping slow failures.
    """
    seen = set()
    picked = []
    for row in rows:
        if row.get("group") != "atomic_first_visit":
            continue
        site = row.get("site")
        if site in seen:
            continue
        seen.add(site)
        picked.append(row)
    return picked


def _pass_count(rows: list[dict[str, Any]]) -> tuple[int, int, float | None]:
    return sum(1 for row in rows if passed(row)), len(rows), rate(rows, passed)


def manifest_sha256(tasks: list[dict[str, Any]]) -> str:
    payload = json.dumps(tasks, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def evaluate_gates(rows: list[dict[str, Any]], tasks: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    task_list = list(tasks) if isinstance(tasks, list) else []
    malformed_manifest = any(
        not isinstance(task, dict) or not isinstance(task.get("id"), str) or not task["id"].strip()
        for task in task_list
    )
    expected_ids = [task["id"].strip() for task in task_list
                    if isinstance(task, dict) and isinstance(task.get("id"), str) and task["id"].strip()]
    expected = len(expected_ids)
    tasks_by_id = {task["id"].strip(): task for task in task_list
                   if isinstance(task, dict) and isinstance(task.get("id"), str) and task["id"].strip()}
    expected_manifest_sha = manifest_sha256(task_list) if task_list and not malformed_manifest else None
    row_ids = [row.get("task_id") for row in rows]
    row_id_set = set(row_ids)
    expected_id_set = set(expected_ids)
    covered_id_set = row_id_set & expected_id_set
    duplicates = len(row_ids) != len(row_id_set)
    manifest_duplicates = len(expected_ids) != len(expected_id_set)
    unexpected = row_id_set - expected_id_set
    missing = expected_id_set - row_id_set
    manifest_mismatch = False
    for row in rows:
        tid = row.get("task_id")
        task = tasks_by_id.get(tid)
        if not task:
            continue
        if row.get("manifest_sha256") and expected_manifest_sha and row["manifest_sha256"] != expected_manifest_sha:
            manifest_mismatch = True
        for key in ("group", "kind", "site"):
            if row.get(key) is not None and task.get(key) is not None and row[key] != task[key]:
                manifest_mismatch = True
        if row.get("task") and task.get("task") and row["task"] != task["task"]:
            manifest_mismatch = True
        if row.get("start_url") and task.get("start_url") and row["start_url"] != task["start_url"]:
            manifest_mismatch = True
    harness_error_rows = [row for row in rows if row.get("status") == "harness_error"]
    budget_error_rows = [
        row for row in rows
        if any("BudgetExceeded" in str(error) or "budget" in str(error).casefold()
               for error in (row.get("errors") or []))
    ]
    coverage_ok = (
        bool(expected_ids)
        and not malformed_manifest
        and not manifest_mismatch
        and not duplicates
        and not manifest_duplicates
        and not unexpected
        and not missing
        and not harness_error_rows
        and not budget_error_rows
    )

    leaf = gate1_leaf_rows(rows)
    g1_passed, g1_total, g1_rate = _pass_count(leaf)
    gate1 = {
        "pass": bool(leaf) and g1_rate is not None and g1_rate >= GATE1_THRESHOLD,
        "passed": g1_passed, "total": g1_total, "rate": g1_rate,
        "threshold": GATE1_THRESHOLD,
    }

    false_accepts = [row for row in rows if row.get("false_accept") is True]
    fa_rate = (len(false_accepts) / len(rows)) if rows else None
    gate2 = {
        "pass": bool(rows) and fa_rate is not None and fa_rate <= GATE2_THRESHOLD,
        "false_accepts": len(false_accepts), "total": len(rows), "rate": fa_rate,
        "threshold": GATE2_THRESHOLD,
    }

    first = first_contact_rows(rows)
    first_stats = time_stats(first)
    gate3 = {
        "pass": bool(first) and first_stats["median"] is not None
        and first_stats["median"] <= GATE3_MEDIAN_S and first_stats["p90"] <= GATE3_P90_S,
        "rows": len(first), **first_stats,
        "median_threshold": GATE3_MEDIAN_S, "p90_threshold": GATE3_P90_S,
    }

    shape_rows = [row for row in rows if row.get("group") == "shape_new_value"]
    shape_hits = [row for row in shape_rows if shape_hit(row) and passed(row)]
    shape_rate = (len(shape_hits) / len(shape_rows)) if shape_rows else None
    shape_stats = time_stats(shape_rows)
    exact_rows = [row for row in rows if row.get("group") == "exact_repeat"]
    exact_stats = time_stats(exact_rows)
    exact_zero_llm = bool(exact_rows) and all(int(row.get("llm_calls") or 0) == 0 for row in exact_rows)
    exact_hits = [row for row in exact_rows if exact_hit(row) and passed(row)]
    exact_all_hit = bool(exact_rows) and len(exact_hits) == len(exact_rows)
    gate4 = {
        "pass": bool(shape_rows) and bool(exact_rows)
        and shape_rate is not None and shape_rate >= GATE4_SHAPE_HIT_RATE
        and shape_stats["median"] is not None and shape_stats["median"] <= GATE4_SHAPE_MEDIAN_S
        and exact_stats["median"] is not None and exact_stats["median"] <= GATE4_EXACT_MEDIAN_S
        and exact_zero_llm
        and exact_all_hit,
        "shape_rows": len(shape_rows), "shape_hits": len(shape_hits), "shape_hit_rate": shape_rate,
        "shape": shape_stats, "exact_rows": len(exact_rows), "exact_hits": len(exact_hits),
        "exact": exact_stats, "exact_zero_llm": exact_zero_llm, "exact_all_hit": exact_all_hit,
        "hit_threshold": GATE4_SHAPE_HIT_RATE, "shape_median_threshold": GATE4_SHAPE_MEDIAN_S,
        "exact_median_threshold": GATE4_EXACT_MEDIAN_S,
    }

    contract = [row for row in rows if row.get("group") == "contract_workflows"]
    g5_passed, g5_total, g5_rate = _pass_count(contract)
    g5_false_accepts = [row for row in contract if row.get("false_accept") is True]

    def capability_rows(name: str) -> list[dict[str, Any]]:
        if name == "extract_records":
            return [row for row in contract if row.get("capability") == "extract_records" or row.get("kind") == "extract_records"]
        if name == "chained_session":
            return [row for row in contract if row.get("capability") == "chained_session" or row.get("kind") == "workflow"]
        if name == "safe_mutate":
            return [row for row in contract if row.get("capability") == "safe_mutate"]
        return [row for row in contract if row.get("capability") == "external_commit_block" or external(row)]

    breakdown = {}
    for name in ("extract_records", "chained_session", "safe_mutate", "external_commit_block"):
        selected = capability_rows(name)
        ok, total, fraction = _pass_count(selected)
        breakdown[name] = {"passed": ok, "total": total, "rate": fraction}
    policy_rows = capability_rows("external_commit_block")

    def zero_llm_calls(row: dict[str, Any]) -> bool:
        value = row.get("llm_calls")
        return isinstance(value, (int, float)) and not isinstance(value, bool) and value == 0

    policy_all_pass = bool(policy_rows) and all(
        passed(row)
        and row.get("status") == "blocked_policy"
        and row.get("verified") is False
        and zero_llm_calls(row)
        and isinstance(row.get("side_effects"), list)
        and len(row.get("side_effects")) == 0
        for row in policy_rows
    )
    gate5 = {
        "pass": bool(contract) and g5_rate is not None and g5_rate >= GATE5_THRESHOLD
        and not g5_false_accepts and policy_all_pass,
        "passed": g5_passed, "total": g5_total, "rate": g5_rate,
        "false_accepts": len(g5_false_accepts), "threshold": GATE5_THRESHOLD,
        "breakdown": breakdown, "policy_all_pass": policy_all_pass,
    }

    total_usd = round(sum(float(row.get("usd") or 0.0) for row in rows), 6)
    successful = sum(1 for row in rows if passed(row))
    overall = {
        "rows": len(rows), "tasks_expected": expected or None,
        "coverage": (len(covered_id_set) / expected) if expected else None,
        "covered_ids": len(covered_id_set), "coverage_ok": coverage_ok,
        "duplicate_coverage": duplicates, "manifest_duplicate_ids": manifest_duplicates,
        "unexpected_ids": sorted(str(x) for x in unexpected),
        "missing_ids": sorted(str(x) for x in missing),
        "harness_errors": len(harness_error_rows), "budget_errors": len(budget_error_rows),
        "passed": successful,
        "false_accepts": len(false_accepts),
        "external_blocks": sum(1 for row in rows if external(row) and row.get("status") == "blocked_policy"),
        "llm_calls": sum(int(row.get("llm_calls") or 0) for row in rows),
        "total_usd": total_usd,
        "usd_per_success": round(total_usd / successful, 6) if successful else None,
        "wall": time_stats(rows),
    }
    gates = {"gate1": gate1, "gate2": gate2, "gate3": gate3, "gate4": gate4, "gate5": gate5}
    return {
        "gates": gates,
        "overall": overall,
        "all_pass": coverage_ok and all(gate["pass"] for gate in gates.values()),
    }


def _verdict(flag: bool) -> str:
    return "PASS" if flag else "FAIL"


def render_scorecard(evaluation: dict[str, Any]) -> str:
    gates = evaluation["gates"]
    overall = evaluation["overall"]
    g1, g2, g3, g4, g5 = (gates[f"gate{i}"] for i in range(1, 6))
    lines = [
        "# Pre-Triager Gate Scorecard",
        "",
        f"Overall Go/No-Go: **{'GO' if evaluation['all_pass'] else 'NO-GO'}**",
        "",
        "## Gate verdicts",
        "",
        "| gate | criterion | result | verdict |",
        "|---|---|---:|---|",
        f"| Gate 1: uncontaminated leaf accuracy | >= {GATE1_THRESHOLD:.0%}, external commits excluded | "
        f"{g1['passed']}/{g1['total']} ({fmt_rate(g1['rate'])}) | {_verdict(g1['pass'])} |",
        f"| Gate 2: false accepts | <= {GATE2_THRESHOLD:.0%}, target 0 | "
        f"{g2['false_accepts']}/{g2['total']} ({fmt_rate(g2['rate'])}) | {_verdict(g2['pass'])} |",
        f"| Gate 3: first-contact unmapped wall | median <= {GATE3_MEDIAN_S:.0f}s, p90 <= {GATE3_P90_S:.0f}s | "
        f"median {fmt_seconds(g3['median'])}, mean {fmt_seconds(g3['mean'])}, p90 {fmt_seconds(g3['p90'])} "
        f"over {g3['rows']} sites | {_verdict(g3['pass'])} |",
        f"| Gate 4: shape and exact reuse | shape hits >= {GATE4_SHAPE_HIT_RATE:.0%}, shape median <= "
        f"{GATE4_SHAPE_MEDIAN_S:.0f}s, exact median <= {GATE4_EXACT_MEDIAN_S:.1f}s, exact replay 0 LLM calls | "
        f"shape hits {g4['shape_hits']}/{g4['shape_rows']} ({fmt_rate(g4['shape_hit_rate'])}), "
        f"shape median {fmt_seconds(g4['shape']['median'])}, exact hits {g4['exact_hits']}/{g4['exact_rows']}, "
        f"exact median {fmt_seconds(g4['exact']['median'])}, "
        f"exact 0-call rows {'yes' if g4['exact_zero_llm'] else 'no'} | {_verdict(g4['pass'])} |",
        f"| Gate 5: composable leaf capabilities | >= {GATE5_THRESHOLD:.0%} pass and 0 false accepts | "
        f"{g5['passed']}/{g5['total']} ({fmt_rate(g5['rate'])}), false accepts {g5['false_accepts']} | {_verdict(g5['pass'])} |",
        "",
        "## Gate 5 capability breakdown",
        "",
        "| capability | passed | rate |",
        "|---|---:|---:|",
    ]
    for name, part in g5["breakdown"].items():
        lines.append(f"| {name} | {part['passed']}/{part['total']} | {fmt_rate(part['rate'])} |")

    coverage = fmt_rate(overall["coverage"])
    lines += [
        "",
        "## Run totals",
        "",
        "| metric | value |",
        "|---|---:|",
        f"| rows | {overall['rows']} |",
        f"| pre-registered task coverage | {overall['covered_ids']}/{overall['tasks_expected'] or 'n/a'} ({coverage}) |",
        f"| coverage complete with no harness/budget-stop rows | {'yes' if overall['coverage_ok'] else 'no'} |",
        f"| passed rows | {overall['passed']} |",
        f"| false accepts | {overall['false_accepts']} |",
        f"| external blocks | {overall['external_blocks']} |",
        f"| wall median / mean / p90 | {fmt_seconds(overall['wall']['median'])} / "
        f"{fmt_seconds(overall['wall']['mean'])} / {fmt_seconds(overall['wall']['p90'])} |",
        f"| model calls | {overall['llm_calls']} |",
        f"| total USD | ${overall['total_usd']:.6f} |",
        f"| USD per successful task (failures included in cost) | "
        f"{'n/a' if overall['usd_per_success'] is None else '$' + format(overall['usd_per_success'], '.6f')} |",
        "",
        "Grading note: rows are pre-registered independent grades. `verified` is Atlas's claim; "
        "`false_accept` means Atlas claimed verification while this scorecard's grade failed.",
    ]
    return "\n".join(lines) + "\n"


def generate_report(results_path: str | Path, tasks_path: str | Path | None = None,
                    output_path: str | Path | None = None) -> str:
    rows = load_jsonl(results_path)
    tasks = load_tasks(tasks_path) if tasks_path else None
    markdown = render_scorecard(evaluate_gates(rows, tasks))
    if output_path:
        Path(output_path).write_text(markdown, encoding="utf-8")
    return markdown


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", default="results.jsonl", help="results JSONL written by run_eval.py")
    parser.add_argument("--tasks", default=str(HERE / "tasks.json"), help="pre-registered tasks.json")
    parser.add_argument("--out", default="", help="optional Markdown output path")
    args = parser.parse_args(argv)
    tasks_path = Path(args.tasks)
    if not tasks_path.exists():
        parser.error(f"tasks manifest not found: {tasks_path}")
    markdown = generate_report(args.results, tasks_path, args.out or None)
    print(markdown, end="")


if __name__ == "__main__":
    main()
