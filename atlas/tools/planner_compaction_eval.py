#!/usr/bin/env python3
"""Offline measurement of compact Compass planner syntax on recorded plan caches.

For each cached plan this mechanically compacts compute expressions and default-valued
planner JSON, expands expressions back, and verifies AST, value, and provenance equivalence.
No provider or network calls are made.
"""
from __future__ import annotations

import argparse
import ast
import copy
import json
import statistics
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

ATLAS_ROOT = Path(__file__).resolve().parents[1]
if str(ATLAS_ROOT) not in sys.path:
    sys.path.insert(0, str(ATLAS_ROOT))

from atlas.compass import compact_rewrite  # noqa: E402
from atlas.compass.compute import evaluate, expand_expression  # noqa: E402
from atlas.compass.engine import CompassEngine  # noqa: E402
from atlas.compass.models import CompassAction  # noqa: E402

try:
    import tiktoken
except Exception:  # pragma: no cover - depends on optional local environment
    tiktoken = None


def token_counter():
    if tiktoken is not None:
        encoding = tiktoken.get_encoding("o200k_base")
        return lambda text: len(encoding.encode(text)), "tiktoken:o200k_base"
    return lambda text: max(1, (len(text) + 3) // 4), "chars/4"


def discover_cache_files(roots: list[str]) -> list[Path]:
    files: list[Path] = []
    for raw in roots:
        root = Path(raw)
        if root.is_file() and root.suffix == ".json":
            files.append(root)
        elif root.is_dir() and root.name == "compass-plan-cache":
            files.extend(sorted(root.glob("*.json")))
        elif root.is_dir():
            files.extend(sorted(root.glob("**/compass-plan-cache/*.json")))
    unique = []
    seen = set()
    for path in files:
        resolved = str(path.resolve())
        if resolved not in seen:
            seen.add(resolved)
            unique.append(path)
    return unique


def planner_visible_action(action: dict) -> dict:
    """Remove replay metadata added by the engine after the planner emitted the action."""
    out = copy.deepcopy(action)
    for key in ("verified_output", "map_site_key", "contract_key", "fresh_read", "fresh_read_key"):
        out.pop(key, None)
    return out


def compact_json_action(action: dict) -> dict:
    out = copy.deepcopy(action)
    for key, default in (
        ("task_kind", "extract_value"),
        ("effect_class", "read_only"),
        ("stale", False),
        ("allow_mutation_retry", False),
    ):
        if out.get(key) == default:
            out.pop(key, None)
    for key in ("inputs", "depends_on", "sources", "params"):
        if out.get(key) in ({}, []):
            out.pop(key, None)
    reference_payload = copy.deepcopy(out)
    reference_payload.pop("depends_on", None)
    reference_payload.pop("sources", None)
    reference_text = json.dumps(reference_payload, sort_keys=True)
    implied = set(re.findall(r"@([A-Za-z0-9_-]+)(?:\.[A-Za-z0-9_-]+)*", reference_text))
    depends = out.get("depends_on")
    if isinstance(depends, list) and depends and all(str(dep) in implied for dep in depends):
        out.pop("depends_on", None)
    site = out.get("site")
    start_url = out.get("start_url")
    if isinstance(site, str) and isinstance(start_url, str):
        host = urlparse(start_url).netloc.casefold()
        if host and host == site.casefold():
            out.pop("site", None)
    expression = out.get("expression")
    if isinstance(expression, str):
        out["expression"] = compact_rewrite.compact_expr(expression, (out.get("inputs") or {}).keys())
    return out


def payload_object(record: dict, compact: bool) -> dict:
    actions = [planner_visible_action(action) for action in record.get("actions") or []]
    finish = planner_visible_action(record.get("finish") or {})
    if compact:
        actions = [compact_json_action(action) for action in actions]
        finish = compact_json_action(finish)
    return {"actions": actions, "finish": finish}


def canonical_json(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def ast_dump(expression: str) -> str:
    return ast.dump(ast.parse(expression, mode="eval"), include_attributes=False)


def action_obj(action: dict, expression: str) -> CompassAction:
    return CompassAction(
        type="compute",
        id=str(action.get("id") or "calc"),
        inputs=copy.deepcopy(action.get("inputs") or {}),
        expression=expression,
    )


def verify_plan(record: dict) -> dict:
    goal = str((record.get("key") or {}).get("goal") or "")
    checks = {"expressions": 0, "ast_equal": 0, "values_equal": 0, "provenance_equal": 0, "failures": []}
    engine = CompassEngine(complete=lambda *a, **k: None, solve_step=lambda *a, **k: None)
    engine._goal_text = goal
    for source in record.get("actions") or []:
        if "verified_output" in source:
            source_id = str(source.get("id"))
            engine.values[source_id] = {
                "status": "ok",
                "grounded": True,
                "receipt_origin": source_id,
                "output": copy.deepcopy(source["verified_output"]),
            }
    for action in record.get("actions") or []:
        expression = action.get("expression")
        if not isinstance(expression, str) or not expression.strip():
            continue
        checks["expressions"] += 1
        compact = compact_rewrite.compact_expr(expression, (action.get("inputs") or {}).keys())
        try:
            expanded = expand_expression(compact)
            if ast_dump(expanded) == ast_dump(expression):
                checks["ast_equal"] += 1
            else:
                checks["failures"].append({"action": action.get("id"), "kind": "ast"})

            inputs = engine._resolve_refs(copy.deepcopy(action.get("inputs") or {}))
            original_value = evaluate(expression, inputs)
            compact_value = evaluate(compact, inputs)
            engine.values[str(action.get("id"))] = {
                "status": "ok",
                "grounded": True,
                "receipt_origin": str(action.get("id")),
                "output": copy.deepcopy(original_value),
            }
            if original_value == compact_value:
                checks["values_equal"] += 1
            else:
                checks["failures"].append({"action": action.get("id"), "kind": "value"})

            original_action = action_obj(action, expression)
            compact_action = action_obj(action, compact)
            original_provenance = engine._compute_provenance(original_action, inputs, output_value=original_value)
            compact_provenance = engine._compute_provenance(compact_action, inputs, output_value=compact_value)
            if canonical_json(original_provenance) == canonical_json(compact_provenance):
                checks["provenance_equal"] += 1
            else:
                checks["failures"].append({"action": action.get("id"), "kind": "provenance"})
        except Exception as exc:  # fail closed: report, then outer CLI can assert
            checks["failures"].append({"action": action.get("id"), "kind": "exception", "error": str(exc)})
    return checks


def measure_file(path: Path, count_tokens) -> dict:
    record = json.loads(path.read_text())
    baseline = canonical_json(payload_object(record, compact=False))
    compacted = canonical_json(payload_object(record, compact=True))
    baseline_tokens = count_tokens(baseline)
    compact_tokens = count_tokens(compacted)
    checks = verify_plan(record)
    return {
        "file": str(path),
        "plan": path.stem[:12],
        "baseline_tokens": baseline_tokens,
        "compact_tokens": compact_tokens,
        "reduction_tokens": baseline_tokens - compact_tokens,
        "reduction_pct": 100.0 * (1.0 - compact_tokens / baseline_tokens) if baseline_tokens else 0.0,
        "checks": checks,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots", nargs="*", default=[str(ATLAS_ROOT / "eval" / "results")],
                        help="cache root, results root, compass-plan-cache directory, or cache JSON file")
    parser.add_argument("--json", action="store_true", help="print the full per-plan JSON report")
    parser.add_argument("--no-assert", action="store_true", help="measure even when equivalence checks fail")
    args = parser.parse_args(argv)

    count_tokens, tokenizer_name = token_counter()
    compact_rewrite.TOKEN_LEN = count_tokens
    files = discover_cache_files(args.roots)
    if not files:
        print("error: no compass-plan-cache JSON files found", file=sys.stderr)
        return 2
    rows = [measure_file(path, count_tokens) for path in files]
    reductions = [row["reduction_pct"] for row in rows]
    failures = sum(len(row["checks"]["failures"]) for row in rows)
    summary = {
        "plans": len(rows),
        "tokenizer": tokenizer_name,
        "baseline_tokens": sum(row["baseline_tokens"] for row in rows),
        "compact_tokens": sum(row["compact_tokens"] for row in rows),
        "median_reduction_pct": statistics.median(reductions),
        "mean_reduction_pct": statistics.mean(reductions),
        "expressions": sum(row["checks"]["expressions"] for row in rows),
        "ast_equal": sum(row["checks"]["ast_equal"] for row in rows),
        "values_equal": sum(row["checks"]["values_equal"] for row in rows),
        "provenance_equal": sum(row["checks"]["provenance_equal"] for row in rows),
        "equivalence_failures": failures,
    }
    if args.json:
        print(json.dumps({"summary": summary, "plans": rows}, indent=2, sort_keys=True))
    else:
        print(
            "plans={plans} tokenizer={tokenizer} baseline={baseline_tokens} compact={compact_tokens} "
            "median_reduction={median_reduction_pct:.2f}% mean_reduction={mean_reduction_pct:.2f}% "
            "expressions={expressions} ast={ast_equal}/{expressions} values={values_equal}/{expressions} "
            "provenance={provenance_equal}/{expressions} failures={equivalence_failures}".format(**summary)
        )
    if failures and not args.no_assert:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
