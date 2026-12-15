"""Command-line interface for Atlas Compass."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from ..compass_defaults import DEFAULT_COMPASS_MODEL
from .compass_first import CompassFirst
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


def add_compass_first_parser(subparsers):
    """Register the separate local opt-in ``compass-first`` read-only lookup subcommand."""
    p = subparsers.add_parser(
        "compass-first",
        help="run one local read-only Compass-first lookup over authenticated loopback MCP (default off)",
    )
    p.add_argument("task", help="read-only lookup task")
    p.add_argument("--start-url", required=True, help="approved start URL")
    p.add_argument(
        "--approve-url", dest="approved_urls", action="append", default=[],
        help="explicitly approved URL (repeatable; include start and destination URLs)",
    )
    p.add_argument(
        "--native-lookup", action="store_true",
        help="explicitly opt in to verified native lookup and private method learning",
    )
    p.add_argument("--state-dir", default=None, help="private local directory for reusable method storage")
    p.add_argument("--timeout-s", type=float, default=30.0, help="per-request native lookup timeout (seconds)")
    p.add_argument(
        "--allow-local-fixtures", action="store_true",
        help="allow http://127.0.0.1 / localhost URLs for offline local fixture testing only",
    )
    p.add_argument("--json-out", default=None, help="optional path to write transient JSON result")
    return p


def _interactive_human_chooser():
    """Prompt an interactive human terminal user on unresolved menu choices; abstain otherwise."""
    if not sys.stdin.isatty():
        return None

    async def choose(options: list[dict], rename: bool) -> str | None:
        header = "Confirm renamed link:" if rename else "Choose a link (0 to abstain):"
        print(header, file=sys.stderr)
        for idx, opt in enumerate(options, 1):
            print(f"  [{idx}] {opt.get('label', '')}", file=sys.stderr)
        try:
            raw = input("Selection: ").strip()
            pick = int(raw)
        except (EOFError, KeyboardInterrupt, ValueError):
            return None
        if 1 <= pick <= len(options):
            return options[pick - 1]["ref"]
        return None

    return choose


def run_compass_first(args) -> int:
    """Execute one local opt-in ``atlas compass-first`` request (zero implicit model/API spend)."""
    approved = list(args.approved_urls or [])
    if not approved:
        approved = [args.start_url]

    async def _go():
        async with CompassFirst(
            approved_urls=approved,
            native_lookup_opt_in=bool(args.native_lookup),
            choose=_interactive_human_chooser(),
            browse=None,  # CLI never invokes an implicit paid model or Browser Use fallback.
            state_dir=args.state_dir,
            native_timeout_s=args.timeout_s,
            allow_local_fixtures=bool(args.allow_local_fixtures),
        ) as session:
            return await session.run(args.task, args.start_url)

    result = asyncio.run(_go())
    payload = result.to_dict()
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if result.native_outcome == "verified_native_success" else 2
