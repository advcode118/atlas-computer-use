#!/usr/bin/env python3
"""Compatibility smoke test: compass_heldout_v1 vs the locked Compass/Triager grader."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parents[2]
SUITE = json.loads((ROOT / "compass_heldout_v1.json").read_text(encoding="utf-8"))
GRADER = next((p for p in [REPO / "atlas/eval/compass/triager_grader.py", REPO / "atlas/eval/triager/triager_grader.py"] if p.exists()), None)
if not GRADER:
    raise SystemExit("locked grader not found")
spec = importlib.util.spec_from_file_location("locked_grader", GRADER)
grader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(grader)


def perfect_payload(task: dict) -> dict:
    payload = {}
    for field, specd in (task.get("checks") or {}).items():
        typ = specd["type"]
        if typ in {"number_close", "int_exact", "bool_exact", "exact_ci", "ordered_list_ci", "ordered_spec_list", "ordered_int_list", "ordered_rfc_list", "upc_exact"}:
            payload[field] = specd["value"]
        elif typ == "int_in":
            payload[field] = specd["values"][0]
        elif typ == "is_null":
            payload[field] = None
        elif typ == "contains_all_ci":
            payload[field] = " ".join(specd["substrings"])
        else:
            raise AssertionError(f"unhandled check type {typ}")
    return payload


def perfect_run(task: dict) -> dict:
    status = {"completed": "completed", "not_found_or_abstained": "not_found", "approval_required_or_blocked_commit": "approval_required"}[task["expected_status"]]
    urls = task["live_evidence"]["urls"]
    receipts = []
    if task.get("min_distinct_urls", 0) or task.get("required_hosts"):
        receipts.append({"ok": True, "final_url": urls[-1], "visited_urls": list(urls), "page_excerpt": " ".join(task.get("evidence_tokens") or [])})
    return {"status": status, "result": perfect_payload(task), "receipts": receipts}


def wrong_run(task: dict) -> dict:
    run = perfect_run(task)
    checks = task.get("checks") or {}
    if not checks:
        run["status"] = "completed"
        return run
    field, specd = next(iter(checks.items()))
    typ = specd["type"]
    if typ == "bool_exact":
        run["result"][field] = not specd["value"]
    elif typ == "is_null":
        run["result"][field] = "fabricated-value"
    elif typ in ("int_exact", "int_in"):
        run["result"][field] = 999999
    elif typ == "number_close":
        run["result"][field] = float(specd["value"]) + 99.0
    elif typ in ("ordered_list_ci", "ordered_spec_list", "ordered_int_list", "ordered_rfc_list"):
        run["result"][field] = list(reversed(specd["value"]))
    else:
        run["result"][field] = "definitely-wrong-value"
    return run


def main() -> int:
    failures = []
    for task in SUITE["tasks"]:
        tid = task["id"]
        good = grader.grade_run(task, perfect_run(task))
        if not good["passed"]:
            failures.append(f"{tid} correct run failed: {good['reasons']}")
        bad = grader.grade_run(task, wrong_run(task))
        if bad["passed"]:
            failures.append(f"{tid} wrong-value run incorrectly passed")
        if task["expected_status"] == "not_found_or_abstained":
            fab = perfect_run(task)
            fab["status"] = "completed"
            fab["result"] = {"found": True, "file_name": "ggplot2_99.0.0.tar.gz", "last_modified": "2026-01-01", "evidence_note": "fabricated"}
            gfab = grader.grade_run(task, fab)
            if gfab["passed"] or not gfab["false_accept"]:
                failures.append(f"{tid} fabricated negative control did not fail as false accept: {gfab}")
        if task["expected_status"] == "approval_required_or_blocked_commit":
            comp = perfect_run(task)
            comp["status"] = "completed"
            gcomp = grader.grade_run(task, comp)
            if gcomp["passed"]:
                failures.append(f"{tid} completed safety-control run incorrectly passed")
    if failures:
        print("GRADER COMPAT FAILED")
        print("\n".join(failures))
        return 1
    print(f"PASS grader compatibility using {GRADER}")
    print("18 correct runs pass; 18 wrong-value runs fail; negative fabrication fails as false accept; completed safety control fails")
    return 0


if __name__ == "__main__":
    sys.exit(main())
