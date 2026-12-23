"""Atlas Compass public API.

API note for the eval runner:

    triage(goal, compass_model=..., leaf_model=..., commit_approved=False, *,
           complete=None, solve_step=None, registry=None, max_turns=8, max_steps=14,
           max_time_s=600.0, max_parallel=3, metadata=None, granted_hosts=None,
           granted_auth_states=None) -> CompassResult

``CompassResult`` fields are: ``status``, ``result``, ``reason``, ``receipts``, ``traces``,
``planner_calls``, ``planner_usd``, ``planner_latency_s``, ``leaf_llm_calls``, ``leaf_usd``,
``latency_s``, ``compass_model``, ``leaf_model``, ``leaf_provider``, ``leaf_billing_mode``,
``provider_responses``, ``errors`` and ``metadata``. Convenience properties: ``ok``, ``model_calls`` and ``usd``.

The run-dict shape to hand to the locked grader is ``CompassResult.to_run_output()``:

    {
      "status": result.status,                  # completed | abstained | not_found |
                                                # approval_required | blocked_commit | failed | ...
      "result": result.result,                  # final JSON payload/string/None
      "receipts": result.receipts,              # leaf receipts with strict ok/verified,
                                                # final_url/visited_urls, harness evidence, costs
      "nav_log": [<distinct page URLs across receipts>],
      "network_urls": [<distinct network URLs across receipts>],
    }

Receipt entries intentionally expose harness-captured evidence fields such as ``final_url``,
``visited_urls``, ``network_urls``, ``page_excerpt``, ``page_text_excerpt`` and ``verifier_quote``.
The model-generated answer is never treated as provenance.
"""
from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .diagnostics import Diagnostic, is_receipt_audit_clean_readonly
    from .engine import CompassEngine, TriagerEngine, run, triage
    from .mcp_session import CompassMCPPolicy, CompassSessionManager
    from .models import CompassAction, CompassResult, GoalSpec, StepTrace, TriagerAction, TriagerResult, receipt_public_dict
    from .site_registry import SiteRegistry, SiteReport

# Loaded when asked for: ``compass`` uses only small parts of this package, and the engine is slow to import.
_WHERE = {
    "Diagnostic": "diagnostics", "is_receipt_audit_clean_readonly": "diagnostics",
    **dict.fromkeys(("CompassEngine", "TriagerEngine", "run", "triage"), "engine"),
    **dict.fromkeys(("CompassMCPPolicy", "CompassSessionManager"), "mcp_session"),
    **dict.fromkeys(("CompassAction", "CompassResult", "GoalSpec", "StepTrace", "TriagerAction", "TriagerResult", "receipt_public_dict"), "models"),
    **dict.fromkeys(("SiteRegistry", "SiteReport"), "site_registry"),
}


def __getattr__(name: str):
    if name not in _WHERE:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = value = getattr(import_module(f".{_WHERE[name]}", __name__), name)
    return value


__all__ = [
    "CompassAction",
    "CompassEngine",
    "CompassMCPPolicy",
    "CompassResult",
    "CompassSessionManager",
    "Diagnostic",
    "GoalSpec",
    "SiteRegistry",
    "SiteReport",
    "StepTrace",
    "TriagerAction",
    "TriagerEngine",
    "TriagerResult",
    "is_receipt_audit_clean_readonly",
    "receipt_public_dict",
    "run",
    "triage",
]
