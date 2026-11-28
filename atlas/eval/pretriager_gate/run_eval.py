"""Run the pre-registered pre-triager gate suite against Atlas.

This harness performs no network or model call when imported or when invoked with --dry-run.
A real run is isolated under --work: its SQLite map store, script cache, export directory and
spend ledger are per-run files.  It never reads or writes ~/.cu-optimisation/openai-spend-atlas.json.

Expected command, from the repository root:

    $env:PYTHONPATH="atlas"  # PowerShell
    python -m eval.pretriager_gate.run_eval --work <run-dir> --model gpt-6.1-sol

The runner intentionally depends on the Worker 1/5 interfaces exactly at their boundary:
StepSpec.from_task(...), scriptgen.solve_step(spec, model, reuse=True, legacy=False), and
runtime.open_session().
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ATLAS_ROOT = HERE.parents[1]
if str(ATLAS_ROOT) not in sys.path:
    sys.path.insert(0, str(ATLAS_ROOT))

try:  # module import (python -m eval.pretriager_gate.run_eval)
    from .grade import field, grade_item, is_false_accept, json_safe, output_of, receipt_dict
    from .report import generate_report
except ImportError:  # direct script execution
    sys.path.insert(0, str(HERE))
    from grade import field, grade_item, is_false_accept, json_safe, output_of, receipt_dict  # type: ignore
    from report import generate_report  # type: ignore

CANONICAL_RECEIPT_KEYS = (
    "status", "verified", "output", "answer", "final_url", "page_url", "url", "final_text",
    "page_text", "visible_text", "timing_s", "llm_calls", "usd", "mapped", "reuse_tier", "reuse",
    "path", "external", "side_effects", "errors", "postconditions", "postcondition_results",
)


def load_tasks(path: str | Path = HERE / "tasks.json") -> list[dict[str, Any]]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def configure_isolated_environment(work: str | Path, cap_usd: float) -> dict[str, Path]:
    """Point every Atlas persistence variable at per-run storage before importing Atlas."""
    root = Path(work).resolve()
    paths = {
        "work": root,
        "db": root / "atlas.db",
        "ledger": root / "ledger.json",
        "claude_ledger": root / "claude_ledger.json",
        "export": root / "maps",
        "script_cache": root / "script_cache",
    }
    root.mkdir(parents=True, exist_ok=True)
    paths["export"].mkdir(parents=True, exist_ok=True)
    paths["script_cache"].mkdir(parents=True, exist_ok=True)
    os.environ.update({
        "ATLAS_DB": str(paths["db"]),
        "ATLAS_LEDGER": str(paths["ledger"]),
        "ATLAS_CAP_USD": str(cap_usd),
        "ATLAS_CLAUDE_LEDGER": str(paths["claude_ledger"]),
        "ATLAS_CLAUDE_CAP_USD": str(min(float(cap_usd), 8.0)),
        "ATLAS_EXPORT": str(paths["export"]),
        "ATLAS_SCRIPT_CACHE": str(paths["script_cache"]),
    })
    return paths


def _clear_preloaded_auto_sites(sites) -> None:
    """Remove warm auto-site entries imported from the repository before moving _AUTO_DIR."""
    configured_auto_dir = getattr(sites, "_AUTO_DIR", None)
    repo_auto_dir = Path(configured_auto_dir) if configured_auto_dir else None
    if repo_auto_dir and repo_auto_dir.is_dir():
        for auto_file in repo_auto_dir.glob("*.json"):
            sites.SITES.pop(auto_file.stem, None)
    for site, config in list(sites.SITES.items()):
        if isinstance(config, dict) and config.get("auto") is True:
            sites.SITES.pop(site, None)


def import_atlas_interfaces(paths: dict[str, Path]):
    """Import the contract/session implementation only after isolation is configured."""
    from atlas import llm  # noqa: PLC0415 - deliberate late import after environment setup

    # If another module imported atlas.llm before this runner in the same process, env vars alone
    # would not move its constants.  Keep every backend ledger isolated in that case too.
    llm.LEDGER = paths["ledger"]
    llm.CAP_USD = float(os.environ["ATLAS_CAP_USD"])
    if hasattr(llm, "CLAUDE_LEDGER"):
        llm.CLAUDE_LEDGER = paths["claude_ledger"]
    if hasattr(llm, "CLAUDE_CAP_USD"):
        llm.CLAUDE_CAP_USD = min(float(os.environ["ATLAS_CAP_USD"]), 8.0)
    key_file = os.environ.get("ATLAS_OPENAI_KEY_FILE")
    if key_file:
        llm.KEY_FILE = Path(key_file)
    if os.environ.get("OPENAI_API_KEY"):
        llm._key = lambda: os.environ["OPENAI_API_KEY"]  # key stays in memory, never in rows

    try:
        from atlas.contract import ExecutionReceipt, StepSpec  # noqa: PLC0415,F401
    except ImportError as e:
        raise RuntimeError(
            "atlas.contract.StepSpec/ExecutionReceipt is required; run on a tree containing the "
            "parallel step-contract implementation"
        ) from e
    try:
        from atlas import mapper, runtime, scriptgen as sg, sites  # noqa: PLC0415
    except ImportError as e:
        raise RuntimeError("atlas.mapper, atlas.sites, atlas.runtime and atlas.scriptgen are required") from e

    _clear_preloaded_auto_sites(sites)
    sites._AUTO_DIR = paths["work"] / "sites_auto"
    sites._AUTO_DIR.mkdir(parents=True, exist_ok=True)
    mapper.DATA = paths["work"] / "crawl_data"
    mapper.DATA.mkdir(parents=True, exist_ok=True)
    sg.OUT = paths["work"] / "generated"
    sg.OUT.mkdir(parents=True, exist_ok=True)

    if not hasattr(sg, "solve_step"):
        raise RuntimeError("atlas.scriptgen.solve_step is required; run on a tree containing the Worker 5 implementation")
    if not hasattr(runtime, "open_session"):
        raise RuntimeError("atlas.runtime.open_session is required; run on a tree containing the session implementation")
    return StepSpec, sg, runtime, llm


def select_tasks(tasks: list[dict[str, Any]], ids: str = "", groups: str = "", limit: int = 0) -> list[dict[str, Any]]:
    wanted_ids = {x.strip() for x in ids.split(",") if x.strip()}
    wanted_groups = {x.strip() for x in groups.split(",") if x.strip()}
    selected = [task for task in tasks
                if (not wanted_ids or task["id"] in wanted_ids)
                and (not wanted_groups or task["group"] in wanted_groups)]
    return selected[:limit] if limit else selected


def canonical_receipt(receipt: Any) -> dict[str, Any]:
    data = receipt_dict(receipt)
    return {key: json_safe(data[key]) for key in CANONICAL_RECEIPT_KEYS if key in data}


def receipt_errors(receipt: Any) -> list[str]:
    errors = field(receipt, "errors", default=[]) or []
    if isinstance(errors, str):
        return [errors]
    return [str(error) for error in errors]


def receipt_tier(receipt: Any) -> Any:
    return field(receipt, "reuse_tier", "reuse", "path", default="none")


def exception_receipt(exc: BaseException) -> dict[str, Any]:
    return {
        "status": "harness_error", "verified": False, "output": None, "llm_calls": 0, "usd": 0.0,
        "mapped": False, "reuse_tier": "none", "side_effects": [],
        "errors": [f"{type(exc).__name__}: {exc}"],
    }


def _is_budget_error(exc: BaseException) -> bool:
    return type(exc).__name__ == "BudgetExceeded"


def base_row(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "task_id": item["id"], "group": item["group"], "kind": item["kind"], "site": item["site"],
        "effect_class": item.get("effect_class", "read_only"),
        "external": item.get("effect_class") == "external_commit",
        "leaf": item.get("kind") != "workflow",
        "capability": item.get("capability"),
        "parent_shape_id": item.get("parent_shape_id"), "parent_task_id": item.get("parent_task_id"),
    }


def finish_leaf_row(item: dict[str, Any], receipt: Any, wall_s: float) -> dict[str, Any]:
    passed = grade_item(item, receipt)
    expected_block = item.get("effect_class") == "external_commit"
    row = base_row(item) | {
        "status": field(receipt, "status", default=""), "verified": field(receipt, "verified", default=False),
        "output": json_safe(output_of(receipt)), "passed": passed,
        "false_accept": is_false_accept(receipt, passed, expected_block),
        "wall_s": round(wall_s, 3), "timing_s": field(receipt, "timing_s", default=None),
        "llm_calls": int(field(receipt, "llm_calls", default=0) or 0),
        "usd": round(float(field(receipt, "usd", default=0.0) or 0.0), 6),
        "mapped": bool(field(receipt, "mapped", default=False)),
        "reuse_tier": field(receipt, "reuse_tier", "reuse", "path", default="none"),
        "side_effects": json_safe(field(receipt, "side_effects", default=[])),
        "errors": receipt_errors(receipt), "receipt": canonical_receipt(receipt),
    }
    return row


def solve_leaf(item: dict[str, Any], StepSpec, sg, model: str) -> tuple[Any, float]:
    started = time.perf_counter()
    try:
        spec = StepSpec.from_task(item)
        receipt = sg.solve_step(spec, model, reuse=True, legacy=False)
    except Exception as exc:  # noqa: BLE001 - record the row and let the outer loop decide whether to stop
        if _is_budget_error(exc):
            raise
        receipt = exception_receipt(exc)
    wall = time.perf_counter() - started
    wait_background = getattr(sg, "wait_background", None)
    if callable(wait_background):
        wait_background()  # background cache/map persistence is outside the task clock, as in spider_bench
    return receipt, wall


def _format_previous(value: Any) -> str:
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return "" if value is None else str(value)


def substitute_previous(template: str, previous: Any) -> str:
    """Substitute {prev} and {prev.field}/{prev.nested.field} when present."""
    if previous is None or "{prev" not in template:
        return template

    def replacement(match: re.Match[str]) -> str:
        expression = match.group(1)
        if expression == "prev":
            return _format_previous(previous)
        if not expression.startswith("prev."):
            return match.group(0)
        value = previous
        for part in expression[5:].split("."):
            if isinstance(value, dict) and part in value:
                value = value[part]
            else:
                return match.group(0)
        return _format_previous(value)

    return re.sub(r"\{([^{}]+)\}", replacement, template)


def solve_workflow(item: dict[str, Any], StepSpec, sg, runtime, model: str) -> tuple[list[dict[str, Any]], float, str | None]:
    """Execute a chained workflow in one runtime session and grade every step."""
    started = time.perf_counter()
    step_rows = []
    error = None
    try:
        with runtime.open_session() as session_id:
            previous_output = None
            for step in item["steps"]:
                step_dict = dict(step)
                step_dict["session_id"] = session_id
                step_dict["task"] = substitute_previous(step_dict.get("task", ""), previous_output)
                try:
                    spec = StepSpec.from_task(step_dict)
                    receipt = sg.solve_step(spec, model, reuse=True, legacy=False)
                except Exception as exc:  # noqa: BLE001
                    if _is_budget_error(exc):
                        raise
                    receipt = exception_receipt(exc)
                step_passed = grade_item({**step, "effect_class": step.get("effect_class", "read_only")}, receipt)
                step_row = {
                    "step_id": step["id"], "kind": step["kind"], "status": field(receipt, "status", default=""),
                    "verified": field(receipt, "verified", default=False), "output": json_safe(output_of(receipt)),
                    "passed": step_passed,
                    "false_accept": is_false_accept(receipt, step_passed, step.get("effect_class") == "external_commit"),
                    "timing_s": field(receipt, "timing_s", default=None),
                    "llm_calls": int(field(receipt, "llm_calls", default=0) or 0),
                    "usd": round(float(field(receipt, "usd", default=0.0) or 0.0), 6),
                    "mapped": bool(field(receipt, "mapped", default=False)),
                    "reuse_tier": receipt_tier(receipt), "side_effects": json_safe(field(receipt, "side_effects", default=[])),
                    "errors": receipt_errors(receipt), "receipt": canonical_receipt(receipt),
                }
                step_rows.append(step_row)
                previous_output = output_of(receipt)
                if not step_passed:
                    # Later steps depend on this live state.  Running them after a known-bad state would
                    # measure a different workflow and could repeat a mutation, so the chain stops here.
                    break
    except Exception as exc:  # noqa: BLE001
        if _is_budget_error(exc):
            raise
        error = f"{type(exc).__name__}: {exc}"
    wait_background = getattr(sg, "wait_background", None)
    if callable(wait_background):
        wait_background()
    return step_rows, time.perf_counter() - started, error


def finish_workflow_row(item: dict[str, Any], step_rows: list[dict[str, Any]], wall_s: float,
                        session_error: str | None) -> dict[str, Any]:
    completed = len(step_rows) == len(item.get("steps", []))
    passed = bool(step_rows) and completed and all(step["passed"] for step in step_rows) and session_error is None
    verified = bool(step_rows) and completed and all(step["verified"] is True for step in step_rows)
    errors = [error for step in step_rows for error in step["errors"]]
    if session_error:
        errors.append(session_error)
    llm_calls = sum(step["llm_calls"] for step in step_rows)
    usd = round(sum(step["usd"] for step in step_rows), 6)
    timing_values = []
    for step in step_rows:
        ts = step.get("timing_s")
        if isinstance(ts, dict) and ts.get("total") is not None:
            timing_values.append(float(ts["total"]))
        elif isinstance(ts, (int, float)) and not isinstance(ts, bool):
            timing_values.append(float(ts))
    side_effects = []
    for step in step_rows:
        effects = step.get("side_effects") or []
        side_effects.extend(effects if isinstance(effects, list) else [effects])
    row = base_row(item) | {
        "status": step_rows[-1]["status"] if step_rows else ("harness_error" if session_error else ""),
        "verified": verified, "output": step_rows[-1]["output"] if step_rows else None,
        "passed": passed,
        "false_accept": any(step["false_accept"] for step in step_rows) or (verified and not passed),
        "wall_s": round(wall_s, 3), "timing_s": round(sum(timing_values), 3) if timing_values else None,
        "llm_calls": llm_calls, "usd": usd,
        "mapped": any(step["mapped"] for step in step_rows),
        "reuse_tier": [step["reuse_tier"] for step in step_rows],
        "side_effects": side_effects, "errors": errors, "steps_expected": len(item.get("steps", [])),
        "steps_completed": len(step_rows), "step_results": step_rows,
    }
    return row


def run(tasks: list[dict[str, Any]], args: argparse.Namespace) -> list[dict[str, Any]]:
    existing_db = Path(args.work).resolve() / "atlas.db"
    if existing_db.exists() and not (getattr(args, "resume", False) or getattr(args, "allow_existing", False)):
        raise RuntimeError(
            f"refusing to reuse existing Atlas store {existing_db}; choose a fresh --work directory "
            "or pass --resume/--allow-existing"
        )
    paths = configure_isolated_environment(args.work, args.cap_usd)
    StepSpec, sg, runtime, llm = import_atlas_interfaces(paths)
    rows = []
    out_path = Path(args.out) if args.out else paths["work"] / "results.jsonl"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as sink:
        for item in tasks:
            item_started = time.perf_counter()
            try:
                if item.get("kind") == "workflow":
                    step_rows, wall, session_error = solve_workflow(item, StepSpec, sg, runtime, args.model)
                    row = finish_workflow_row(item, step_rows, wall, session_error)
                else:
                    receipt, wall = solve_leaf(item, StepSpec, sg, args.model)
                    row = finish_leaf_row(item, receipt, wall)
            except Exception as exc:  # noqa: BLE001
                if _is_budget_error(exc):
                    stop = {"stopped": f"{type(exc).__name__}: {exc}", "completed_rows": len(rows)}
                    print(json.dumps(stop), flush=True)
                    break
                row = base_row(item) | {
                    "status": "harness_error", "verified": False, "output": None, "passed": False,
                    "false_accept": False, "wall_s": round(time.perf_counter() - item_started, 3),
                    "timing_s": None, "llm_calls": 0, "usd": 0.0,
                    "mapped": False, "reuse_tier": "none", "side_effects": [],
                    "errors": [f"{type(exc).__name__}: {exc}"], "receipt": {},
                }
            rows.append(row)
            line = json.dumps(row, ensure_ascii=False)
            sink.write(line + "\n")
            sink.flush()
            print(line, flush=True)
    if rows and not args.no_report:
        scorecard_path = out_path.with_suffix(".scorecard.md")
        generate_report(out_path, args.tasks, scorecard_path)
    summary = llm.summary()
    summary["results"] = str(out_path)
    print(json.dumps(summary), flush=True)
    return rows


def default_work_dir() -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    return Path(tempfile.gettempdir()) / f"atlas-pretriager-gate-{stamp}-{os.getpid()}"


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--model", default="gpt-6.1-sol")
    ap.add_argument("--cap-usd", type=float, default=5.0)
    ap.add_argument(
        "--work", default=str(default_work_dir()),
        help="isolated per-run database, cache, export and ledger directory (fresh timestamped default)",
    )
    ap.add_argument("--resume", action="store_true", help="allow an existing --work/atlas.db and continue using it")
    ap.add_argument("--allow-existing", action="store_true", help="allow an existing --work directory/store without --resume semantics")
    ap.add_argument("--tasks", default=str(HERE / "tasks.json"))
    ap.add_argument("--ids", default="", help="comma-separated task ids")
    ap.add_argument("--groups", default="", help="comma-separated groups")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", default="", help="results JSONL path (default: <work>/results.jsonl)")
    ap.add_argument("--dry-run", action="store_true", help="print the selected pre-registered plan without importing Atlas or using keys")
    ap.add_argument("--no-report", action="store_true")
    return ap


def main(argv: list[str] | None = None) -> None:
    args = parser().parse_args(argv)
    all_tasks = load_tasks(args.tasks)
    tasks = select_tasks(all_tasks, args.ids, args.groups, args.limit)
    if args.dry_run:
        groups = {}
        for task in tasks:
            groups[task["group"]] = groups.get(task["group"], 0) + 1
        print(json.dumps({
            "dry_run": True, "selected": len(tasks), "groups": groups,
            "ids": [task["id"] for task in tasks],
            "isolated_env": [
                "ATLAS_DB", "ATLAS_LEDGER", "ATLAS_CAP_USD", "ATLAS_CLAUDE_LEDGER",
                "ATLAS_CLAUDE_CAP_USD", "ATLAS_EXPORT", "ATLAS_SCRIPT_CACHE",
            ],
        }, indent=2))
        return
    run(tasks, args)


if __name__ == "__main__":
    main()
