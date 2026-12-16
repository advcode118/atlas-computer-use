"""Command-line interface for Atlas Compass."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..compass_defaults import DEFAULT_COMPASS_MODEL
from .engine import DEFAULT_MAX_PARALLEL, triage

DEFAULT_LEAF_MODEL = "openai:gpt-6.1-sol@medium"


def add_parser(subparsers):
    """Register the ``compass`` subcommand on an argparse subparser collection."""
    p = subparsers.add_parser(
        "compass",
        help="plan and execute a multi-step web goal through verified Atlas leaf steps",
    )
    p.add_argument("goal")
    p.add_argument("--compass-model", default=None,
                   help=f"planner model spec (default: {DEFAULT_COMPASS_MODEL})")
    p.add_argument("--triager-model", dest="triager_model", default=None, help=argparse.SUPPRESS)
    p.add_argument("--leaf-model", default=DEFAULT_LEAF_MODEL,
                   help=f"leaf script/verifier model spec; OpenAI/Claude, medium effort (default: {DEFAULT_LEAF_MODEL})")
    p.add_argument("--json-out", help="write the full CompassResult JSON to this file")
    p.add_argument("--commit-approved", action="store_true",
                   help="explicitly approve external-commit steps for this run")
    p.add_argument("--max-turns", type=int, default=None,
                   help="explicit turn sanity-ceiling override (default: 200)")
    p.add_argument("--max-steps", type=int, default=None,
                   help="explicit action sanity-ceiling override (default: 400)")
    p.add_argument("--max-wall-s", "--max-time-s", dest="max_time_s", type=float, default=600.0,
                   help="base per-goal wall-time budget in seconds (default: 600)")
    p.add_argument("--hard-max-wall-s", dest="hard_max_time_s", type=float, default=1500.0,
                   help="absolute per-goal wall-time ceiling in seconds (default: 1500)")
    p.add_argument("--max-parallel", type=int, default=DEFAULT_MAX_PARALLEL)
    p.add_argument("--grant-host", dest="granted_hosts", action="append", default=None,
                   help="restrict leaf/mapping execution to this host; repeatable (default: unrestricted)")
    p.add_argument("--grant-auth-state", dest="granted_auth_states", action="append", default=None,
                   help="permit this named auth state for leaf steps; repeatable (default: none)")
    p.add_argument("--no-plan-reuse", action="store_true",
                   help="disable goal-level replay of previously verified read-only plans")
    return p


def run(args) -> int:
    """Execute one parsed CLI triage request.  Returns a process exit code."""
    compass_model = args.compass_model
    if compass_model is None and args.triager_model is None:
        compass_model = DEFAULT_COMPASS_MODEL
    result = triage(
        args.goal,
        compass_model=compass_model,
        triager_model=args.triager_model,
        leaf_model=args.leaf_model,
        commit_approved=args.commit_approved,
        max_turns=args.max_turns,
        max_steps=args.max_steps,
        max_time_s=args.max_time_s,
        hard_max_time_s=args.hard_max_time_s,
        max_parallel=args.max_parallel,
        granted_hosts=args.granted_hosts,
        granted_auth_states=args.granted_auth_states,
        plan_reuse=not args.no_plan_reuse,
    )
    payload = result.to_dict()
    text = json.dumps(payload, ensure_ascii=False, indent=1)
    if args.json_out:
        path = Path(args.json_out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n", encoding="utf-8")
    summary = {
        "status": result.status,
        "result": result.result,
        "reason": result.reason,
        "receipts": len(result.receipts),
        "planner_calls": result.planner_calls,
        "model_calls": result.model_calls,
        "usd": round(result.usd, 6),
        "latency_s": round(result.latency_s, 2),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    if args.json_out:
        print(f"wrote {args.json_out}", file=sys.stderr)
    return 0 if result.status in ("completed", "abstained", "not_found", "approval_required") else 1
