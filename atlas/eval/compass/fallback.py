"""Compass -> Browser-Use cascade for the eval runner.

When Compass abstains, fails or times out on a task (never when it answered, and never on an approval
refusal), the same task is handed to the suite's Browser-Use baseline runner. The cascade row records
both stages: its wall time and spend are the Compass attempt plus the fallback, and its verdict is the
fallback's grade. Compass-only fields on the row are left untouched so both views stay reportable.
"""

from __future__ import annotations

import asyncio
import importlib.util
import time
from pathlib import Path
from typing import Any, Callable

EVAL_DIR = Path(__file__).resolve().parents[1]
FALLBACK_STATUSES = frozenset({"abstained", "failed", "timeout", "harness_error"})


def needs_fallback(row: dict[str, Any]) -> bool:
    return not row.get("passed") and not row.get("false_accept") and str(row.get("status")) in FALLBACK_STATUSES


def _suite_baselines(suite_name: str):
    path = EVAL_DIR / f"compass_{suite_name}" / "run_baselines.py"
    if not path.exists():
        raise RuntimeError(f"no Browser-Use baseline runner for suite {suite_name!r} at {path}")
    spec = importlib.util.spec_from_file_location(f"_cascade_baselines_{suite_name}", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


_CACHE: dict[str, Any] = {}


def run_browser_use_fallback(task: dict[str, Any], row: dict[str, Any], *, suite_name: str,
                             grade_fn: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]],
                             ledger: str, cap_usd: float, model: str = "gpt-6.1-sol") -> dict[str, Any]:
    """Run Browser-Use on ``task`` and return the cascade summary for this row."""
    key = f"{suite_name}|{ledger}"
    if key not in _CACHE:
        mod = _suite_baselines(suite_name)
        _CACHE[key] = (mod, mod._load_openai_key(), mod.SpendTracker(Path(ledger), cap_usd))
    mod, api_key, spend = _CACHE[key]
    t0 = time.perf_counter()
    try:
        ro, usd, calls = asyncio.run(mod.run_browser_use_task(task, api_key, model, spend))
        error = None
    except Exception as exc:  # noqa: BLE001 - a failed fallback is a failed cascade row, not a harness crash
        ro = mod._build_run_output(task, final_text_reply=f"TASK_FAILED: {exc}", visited_urls=[],
                                   page_text="", requests_log=[], submitted_write=False)
        usd, calls, error = 0.0, 0, f"{type(exc).__name__}: {exc}"
    fb_wall = round(time.perf_counter() - t0, 3)
    grade = grade_fn(task, ro)
    compass_usd = float(row.get("usd") or 0.0)
    return {
        "used": True,
        "arm": "browser_use",
        "passed": bool(grade.get("passed")),
        "false_accept": bool(grade.get("false_accept")),
        "status": ro.get("status"),
        "wall_s": round(float(row.get("wall_s") or 0.0) + fb_wall, 3),
        "usd": round(compass_usd + float(usd or 0.0), 6),
        "fallback_wall_s": fb_wall,
        "fallback_usd": round(float(usd or 0.0), 6),
        "fallback_llm_calls": calls,
        "fallback_reasons": grade.get("reasons") or [],
        "fallback_error": error,
        "fallback_result": ro.get("result"),
    }


def compass_only_cascade(row: dict[str, Any]) -> dict[str, Any]:
    return {"used": False, "passed": bool(row.get("passed")), "false_accept": bool(row.get("false_accept")),
            "status": row.get("status"), "wall_s": row.get("wall_s"), "usd": row.get("usd")}
