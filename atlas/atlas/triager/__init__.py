"""Atlas triager public API.

API note for the eval runner:

    triage(goal, triager_model=..., leaf_model=..., commit_approved=False, *,
           complete=None, solve_step=None, registry=None, max_turns=8, max_steps=14,
           max_time_s=600.0, max_parallel=3, metadata=None, granted_hosts=None,
           granted_auth_states=None) -> TriagerResult

``TriagerResult`` fields are: ``status``, ``result``, ``reason``, ``receipts``, ``traces``,
``planner_calls``, ``planner_usd``, ``planner_latency_s``, ``leaf_llm_calls``, ``leaf_usd``,
``latency_s``, ``triager_model``, ``leaf_model``, ``leaf_provider``, ``leaf_billing_mode``,
``provider_responses``, ``errors`` and ``metadata``. Convenience properties: ``ok``, ``model_calls`` and ``usd``.

The run-dict shape to hand to the locked grader is ``TriagerResult.to_run_output()``:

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

from .engine import TriagerEngine, triage
from .models import GoalSpec, StepTrace, TriagerAction, TriagerResult, receipt_public_dict
from .site_registry import SiteRegistry, SiteReport

__all__ = [
    "GoalSpec",
    "SiteRegistry",
    "SiteReport",
    "StepTrace",
    "TriagerAction",
    "TriagerEngine",
    "TriagerResult",
    "receipt_public_dict",
    "triage",
]
