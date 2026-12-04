"""Five-arm live benchmark runners with strict paid-API spend accounting.

Arms:
  1. atlas_direct   — Atlas automap + scriptgen.solve_script (Track 1: Cold / Exact Warm / Shape Reuse)
  2. compass        — CompassEngine autonomous (Track 2: Cold / Exact Warm)
  3. compass_mcp    — Real `atlas.compass.mcp_server` stdio MCP driven by Claude Sonnet 5.5 (Track 2: Cold / Exact Warm)
  4. playwright_mcp — Real `@playwright/mcp` stdio MCP driven by the SAME Claude Sonnet 5.5 host loop (Cold only)
  5. browser_use    — Real `browser_use` 1.0.3 with ChatAnthropic("claude-sonnet-5-5") headless Chromium (Cold only)
"""
from __future__ import annotations

import asyncio
import copy
import functools
import inspect
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections import Counter
from contextlib import contextmanager, nullcontext
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from atlas import automap, llm, mapper, providers, scriptgen, siteprobe, sites, stale, store
from atlas.compass import plan_cache
from atlas.compass.engine import CompassEngine
from atlas.compass.mcp_session import _canonicalize_receipt_for_audit, _commit_safety_audit
from atlas.compass.models import GoalSpec

try:
    from . import claude_mcp_host
except ImportError:  # pragma: no cover
    import claude_mcp_host  # type: ignore[no-redef]

ANTHROPIC_MODEL = "claude-sonnet-5-5"
PLAYWRIGHT_MCP_VERSION = "0.0.86"
PLAYWRIGHT_MCP_PACKAGE = f"@playwright/mcp@{PLAYWRIGHT_MCP_VERSION}"
OPENAI_LEAF_MODEL = "gpt-6.1-sol"
COMPASS_PLANNER_MODEL = "anthropic:claude-sonnet-5-5"
COMPASS_LEAF_MODEL = "openai:gpt-6.1-sol@medium"

SKILL_MD_PATH = Path(__file__).resolve().parents[2] / "skills" / "compass-mcp" / "SKILL.md"
COMPASS_MCP_HOST_INTERACTIVE_ENV = "ATLAS_COMPASS_MCP_HOST_INTERACTIVE"
COMPASS_MCP_HOST_BACKEND_ENV = "ATLAS_COMPASS_MCP_HOST_BACKEND"
COMPASS_MCP_HOST_BACKEND_ANTHROPIC = "anthropic"
COMPASS_MCP_HOST_BACKEND_CLAUDE_CLI_SUBSCRIPTION = "claude_cli_subscription"
COMPASS_MCP_HOST_BACKEND_STDIO_DIRECT = "stdio_direct"
COMPASS_MCP_HOST_BACKENDS = frozenset({
    COMPASS_MCP_HOST_BACKEND_ANTHROPIC,
    COMPASS_MCP_HOST_BACKEND_CLAUDE_CLI_SUBSCRIPTION,
    COMPASS_MCP_HOST_BACKEND_STDIO_DIRECT,
})
COMPASS_MCP_HOST_COST_ACTUAL = "anthropic_api_actual_usd"
COMPASS_MCP_HOST_COST_API_EQUIVALENT = "subscription_api_equivalent_allowance_not_actual_api_spend"
# Leave a small reporting/teardown margin inside the outer benchmark deadline.  MCP client
# cancellation does not kill the autonomous Compass server worker, so the selected solve read
# timeout is explicit row telemetry rather than an implicit low-level 90s cap.
COMPASS_SOLVE_READ_TIMEOUT_MARGIN_S = 0.5
COMPASS_MCP_INTERACTIVE_TOOL_ALLOWLIST = frozenset({
    "compass_start_goal",
    "compass_inspect_site",
    "compass_ensure_map",
    "compass_call_action",
    "compass_create_action",
    "compass_run_step",
    "compass_run_batch",
    "compass_compute",
    "compass_finish",
    "compass_abstain",
    "compass_status",
    "compass_close_session",
})


def _compass_planner_model() -> str:
    """Operator-selected Compass planner model, validated before any subprocess or paid dispatch."""
    raw = os.environ.get("ATLAS_PLANNER_MODEL")
    if raw is None:
        return COMPASS_PLANNER_MODEL
    value = raw.strip()
    if not value:
        raise ValueError("ATLAS_PLANNER_MODEL must not be empty")
    # parse_model_spec performs local provider/model/effort validation only; it makes no provider call.
    providers.parse_model_spec(value)
    return value


def _model_spec_provider(model: str | None) -> str | None:
    try:
        return providers.parse_model_spec(str(model or "")).provider
    except (TypeError, ValueError):
        return None


def _compass_mcp_host_interactive_enabled() -> bool:
    """Explicit escape hatch for the legacy host-orchestrated low-level Compass MCP arm."""
    return os.environ.get(COMPASS_MCP_HOST_INTERACTIVE_ENV, "").strip().lower() in {"1", "true", "yes", "on"}


def _compass_mcp_orchestration_mode() -> str:
    return "host_interactive" if _compass_mcp_host_interactive_enabled() else "server_autonomous"


def _compass_mcp_host_backend() -> str:
    raw = os.environ.get(COMPASS_MCP_HOST_BACKEND_ENV, COMPASS_MCP_HOST_BACKEND_ANTHROPIC).strip().lower()
    backend = raw
    if backend not in COMPASS_MCP_HOST_BACKENDS:
        allowed = ", ".join(sorted(COMPASS_MCP_HOST_BACKENDS))
        raise ValueError(f"{COMPASS_MCP_HOST_BACKEND_ENV} must be one of: {allowed}; got {raw!r}")
    return backend


def _compass_mcp_host_backend_or_invalid() -> str:
    try:
        return _compass_mcp_host_backend()
    except ValueError:
        return "invalid"


def _compass_mcp_host_cost_basis(backend: str) -> str:
    if backend == COMPASS_MCP_HOST_BACKEND_CLAUDE_CLI_SUBSCRIPTION:
        return COMPASS_MCP_HOST_COST_API_EQUIVALENT
    if backend == COMPASS_MCP_HOST_BACKEND_ANTHROPIC:
        return COMPASS_MCP_HOST_COST_ACTUAL
    if backend == COMPASS_MCP_HOST_BACKEND_STDIO_DIRECT:
        return "none_deterministic_stdio_client"
    return "invalid_no_host_dispatch"


def _compass_mcp_host_metadata(backend: str, orchestration: str) -> dict[str, Any]:
    subscription = backend == COMPASS_MCP_HOST_BACKEND_CLAUDE_CLI_SUBSCRIPTION
    return {
        "host_backend": backend,
        "mcp_orchestration": orchestration,
        "host_cost_basis": _compass_mcp_host_cost_basis(backend),
        "host_llm_call_basis": (
            "logical_official_claude_cli_host_invocations"
            if subscription
            else ("none_deterministic_stdio_client" if backend == COMPASS_MCP_HOST_BACKEND_STDIO_DIRECT else "anthropic_messages_api_calls")
        ),
        "subscription_cost_contract": {
            "api_equivalent_is_allowance_not_actual_api_spend": True,
            "writes_paid_provider_ledgers": False,
            "remaining_budget_is_conservative_comparison_allowance": True,
        } if subscription else None,
    }


class BudgetCapHit(RuntimeError):
    """Raised when the local benchmark safety cap is reached before making a paid call."""


class UnpricedHostCall(RuntimeError):
    """A dispatched host request may have incurred unpriceable spend."""


def _clear_process_local_web_caches() -> None:
    """Drop process-local probe/automap negative caches for one cold-store boundary."""
    cache_specs = (
        (getattr(siteprobe, "_CACHE", None), getattr(siteprobe, "_LOCK", None)),
        (getattr(automap, "_FAILED", None), getattr(automap, "_GUARD", None)),
    )
    for cache, lock in cache_specs:
        if not isinstance(cache, dict):
            continue
        guard = lock if hasattr(lock, "__enter__") else nullcontext()
        with guard:
            cache.clear()


def _plan_cache_module_globals() -> dict[str, object]:
    """Existing process-global plan-cache root overrides, if this Atlas version exposes any."""
    names = ("CACHE_ROOT", "PLAN_CACHE_DIR", "ROOT", "CACHE_DIR")
    return {name: getattr(plan_cache, name) for name in names if hasattr(plan_cache, name)}


@contextmanager
def isolated_atlas_store(store_root: Path):
    """Bind every mutable Atlas store/data path to one benchmark task store.

    The process-local module globals are patched for direct arms, while the yielded
    environment is passed to MCP subprocesses.  ``sites.SITES`` is snapshotted and
    repopulated only from non-auto built-ins plus this store's own ``sites_auto``
    files, so a site registered by an earlier cold task can never bleed into another
    cold task through module state.  Process-local web probes, automap failure
    caches, Compass plan-cache files, and asynchronous compile writes are confined
    to (or drained at) the same boundary.
    """
    store_root.mkdir(parents=True, exist_ok=True)
    db_path = store_root / "atlas.db"
    scripts_dir = store_root / "scripts"
    export_dir = store_root / "maps"
    export_priv = store_root / "maps_private"
    auto_dir = store_root / "sites_auto"
    generated_dir = store_root / "generated"
    data_dir = store_root / "data"
    plan_cache_dir = store_root / "plan_cache"
    for directory in (scripts_dir, export_dir, export_priv, auto_dir, generated_dir, data_dir, plan_cache_dir):
        directory.mkdir(exist_ok=True)

    old_attrs = (store.DB, store.DB_URL, store.SCRIPT_CACHE, store.EXPORT, store.EXPORT_PRIVATE)
    old_module_attrs = (sites._AUTO_DIR, scriptgen.OUT, mapper.DATA, stale.DATA)
    old_plan_globals = _plan_cache_module_globals()
    old_sites = copy.deepcopy(sites.SITES)
    env_keys = (
        "ATLAS_DB", "ATLAS_DB_URL", "ATLAS_SCRIPT_CACHE", "ATLAS_EXPORT", "ATLAS_EXPORT_PRIVATE",
        "ATLAS_HTTP", "ATLAS_SITES_AUTO", "ATLAS_GENERATED", "ATLAS_DATA", "ATLAS_PLAN_CACHE_DIR",
    )
    old_env = {k: os.environ.get(k) for k in env_keys}
    _clear_process_local_web_caches()
    try:
        store.DB = db_path
        store.DB_URL = None
        store.SCRIPT_CACHE = scripts_dir
        store.EXPORT = export_dir
        store.EXPORT_PRIVATE = export_priv
        sites._AUTO_DIR = auto_dir
        scriptgen.OUT = generated_dir
        mapper.DATA = data_dir
        stale.DATA = data_dir
        for name in old_plan_globals:
            setattr(plan_cache, name, plan_cache_dir)
        sites.SITES.clear()
        sites.SITES.update(copy.deepcopy({
            key: cfg for key, cfg in old_sites.items()
            if not (isinstance(cfg, dict) and cfg.get("auto"))
        }))
        sites.load_auto_sites()

        env_updates = {
            "ATLAS_DB": str(db_path),
            "ATLAS_SCRIPT_CACHE": str(scripts_dir),
            "ATLAS_EXPORT": str(export_dir),
            "ATLAS_EXPORT_PRIVATE": str(export_priv),
            "ATLAS_HTTP": "1",
            "ATLAS_SITES_AUTO": str(auto_dir),
            "ATLAS_GENERATED": str(generated_dir),
            "ATLAS_DATA": str(data_dir),
            "ATLAS_PLAN_CACHE_DIR": str(plan_cache_dir),
        }
        os.environ.update(env_updates)
        os.environ.pop("ATLAS_DB_URL", None)
        yield env_updates
    finally:
        # A compile thread belongs to the store whose execution produced it.  Newer Atlas
        # versions expose an explicit drain hook; call it while those store globals are
        # still bound so no late write crosses into the next cold namespace or the host store.
        drain_compile_threads = getattr(scriptgen, "drain_compile_threads", None)
        if callable(drain_compile_threads):
            try:
                drain_compile_threads()
            except Exception:
                pass
        _clear_process_local_web_caches()
        store.DB, store.DB_URL, store.SCRIPT_CACHE, store.EXPORT, store.EXPORT_PRIVATE = old_attrs
        sites._AUTO_DIR, scriptgen.OUT, mapper.DATA, stale.DATA = old_module_attrs
        for name, value in old_plan_globals.items():
            setattr(plan_cache, name, value)
        sites.SITES.clear()
        sites.SITES.update(old_sites)
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _anthropic_counts_cost(counts: dict[str, int], model: str = ANTHROPIC_MODEL) -> float:
    norm = {
        "input_tokens": int(counts.get("input_tokens") or 0),
        "cache_creation_input_tokens": int(counts.get("cache_creation_input_tokens") or 0),
        "cache_read_input_tokens": int(counts.get("cache_read_input_tokens") or 0),
        "output_tokens": int(counts.get("output_tokens") or 0),
    }
    return round(float(providers._anthropic_cost(model, norm)), 8)


def _extract_urls(text: str) -> list[str]:
    return sorted(set(re.findall(r"https?://[^\s\"'<>)\]}]+", text or "")))


def _truncate(text: str, limit: int = 16000) -> str:
    if len(text) <= limit:
        return text
    head = int(limit * 0.75)
    tail = limit - head - 60
    return f"{text[:head]}\n...[truncated {len(text) - limit} chars]...\n{text[-tail:]}"





def _elapsed_wall_s(t0: float) -> float:
    """Elapsed wall time for failure telemetry; never erase a failure as exactly zero."""
    return max(0.001, round(time.perf_counter() - t0, 3))


def _compass_mcp_config_error_row(
    task: dict[str, Any],
    *,
    mode: str,
    timeout_s: float,
    t0: float,
    error: str,
    backend: str,
    orchestration: str,
) -> dict[str, Any]:
    metadata = _compass_mcp_timing_contract_metadata()
    metadata.update(_compass_mcp_host_metadata(backend, orchestration))
    row = {
        "track": 2,
        "arm": "compass_mcp",
        "mode": mode,
        "task_id": task["id"],
        "status": "error",
        "answer": None,
        "error": error,
        "wall_s": _elapsed_wall_s(t0),
        "inner_wall_s": None,
        "llm_calls": 0,
        "host_llm_calls": 0,
        "host_usd": 0.0,
        "host_api_equivalent_usd": 0.0 if backend == COMPASS_MCP_HOST_BACKEND_CLAUDE_CLI_SUBSCRIPTION else None,
        "host_cost_basis": _compass_mcp_host_cost_basis(backend),
        "host_backend": backend,
        "host_reported_cost_usd": None,
        "host_duration_s": None,
        "host_api_duration_s": None,
        "host_num_turns": None,
        "host_adapter_status": None,
        "host_stop_reason": None,
        "host_model": None,
        "host_rate_limit_events": [],
        "subscription_verified": None,
        "host_api_key_source": None,
        "host_compliance_error": None,
        "host_stream_error": None,
        "host_tool_audit": [],
        "usd_planner": 0.0,
        "usd_leaf": 0.0,
        "usd_total": 0.0,
        "usd_total_api_equivalent": 0.0 if backend == COMPASS_MCP_HOST_BACKEND_CLAUDE_CLI_SUBSCRIPTION else None,
        "cache_hit": False,
        "http_replay": False,
        "reuse_tier": None,
        "reuse_tiers": [],
        "timeout_s": timeout_s,
        "hard_max_time_s": timeout_s,
        "tool_call_count": 0,
        "tool_names": [],
        "observed_urls": [],
        "navigation_urls": [],
        "committed_requests": [],
        "host_tokens": {},
        "error_code": "host_backend_config",
        "metadata": metadata,
    }
    row.update(_compass_mcp_null_server_fields(orchestration))
    return row


def _usage_from_exception(exc: BaseException) -> tuple[int, float]:
    """Best-effort settled usage already attached by Atlas/provider accounting."""
    try:
        calls = int(float(getattr(exc, "attempts", 0) or 0))
    except (TypeError, ValueError):
        calls = 0
    try:
        usd = float(getattr(exc, "usd_settled", 0.0) or 0.0)
    except (TypeError, ValueError):
        usd = 0.0
    return max(0, calls), round(max(0.0, usd), 6)


def _anthropic_ledger_snapshot() -> dict[str, Any]:
    """Consistent settled plus unresolved Anthropic ledger state, without mutating the ledger."""
    with providers._anthropic_lock:
        led = providers._read_anthropic_ledger()
        spent_total, reserved_total = providers._anthropic_ledger_totals(led)
        reservations = dict(providers._anthropic_reservation_map(led))
    statuses = [str(entry.get("status") or "reserved") for entry in reservations.values() if isinstance(entry, dict)]
    return {
        "settled_usd": float(spent_total),
        "held_usd": round(float(reserved_total), 6),
        "reservation_count": len(reservations),
        "unreconciled_count": sum(1 for status in statuses if status == "unreconciled"),
    }


def _anthropic_spent_usd() -> float:
    """Settled Anthropic API dollars visible to the shared hard-capped ledger."""
    return float(_anthropic_ledger_snapshot()["settled_usd"])


def _ledger_state(value: Any, settled_fallback: float) -> dict[str, Any]:
    if isinstance(value, dict):
        state = dict(value)
    else:
        state = {}
    def number(key: str, default: float = 0.0) -> float:
        try:
            out = float(state.get(key, default))
        except (TypeError, ValueError):
            out = default
        return out if math.isfinite(out) and out >= 0.0 else default
    def count(key: str) -> int:
        try:
            return max(0, int(state.get(key) or 0))
        except (TypeError, ValueError):
            return 0
    return {
        "settled_usd": round(number("settled_usd", float(settled_fallback)), 6),
        "held_usd": round(number("held_usd"), 6),
        "reservation_count": count("reservation_count"),
        "unreconciled_count": count("unreconciled_count"),
    }


def _reconcile_compass_mcp_cost_row(
    row: dict[str, Any],
    *,
    anthropic_before_usd: float,
    anthropic_after_usd: float,
    host_backend: str,
    planner_model: str,
    terminal_settled: bool,
    dispatch_possible: bool,
    leaf_model: str | None = None,
    anthropic_before_state: dict[str, Any] | None = None,
    anthropic_after_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Reconcile row cost with the shared Anthropic ledger and fail closed on ambiguity."""
    tolerance = 2e-6
    before_state = _ledger_state(anthropic_before_state, 0.0)
    after_state = _ledger_state(anthropic_after_state, 0.0)
    valid_endpoints = all(
        isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value)) and float(value) >= 0.0
        for value in (anthropic_before_usd, anthropic_after_usd)
    )
    before = round(float(anthropic_before_usd), 6) if valid_endpoints else None
    after = round(float(anthropic_after_usd), 6) if valid_endpoints else None
    delta = round(after - before, 6) if before is not None and after is not None else None
    planner_provider = _model_spec_provider(planner_model)
    planner_is_anthropic = planner_provider == "anthropic"

    requested_leaf_model = str(leaf_model or row.get("leaf_model") or "")
    reported_leaf_model = row.get("server_leaf_model") if isinstance(row.get("server_leaf_model"), str) else None
    leaf_model_for_provider = reported_leaf_model or requested_leaf_model
    leaf_provider = row.get("server_leaf_provider") if isinstance(row.get("server_leaf_provider"), str) else None
    leaf_provider = leaf_provider.strip().lower() if leaf_provider else None
    if not leaf_provider:
        leaf_provider = _model_spec_provider(leaf_model_for_provider)
    leaf_is_anthropic = leaf_provider == "anthropic"
    server_anthropic_roles = []
    if planner_is_anthropic:
        server_anthropic_roles.append("planner")
    if leaf_is_anthropic:
        server_anthropic_roles.append("leaf")

    host_actual = round(float(row.get("host_usd") or 0.0), 6) if host_backend == COMPASS_MCP_HOST_BACKEND_ANTHROPIC else 0.0
    server_reported_planner = round(float(row.get("usd_planner") or 0.0), 6)
    server_reported_leaf = round(float(row.get("usd_leaf") or 0.0), 6)
    planner_in_ledger = server_reported_planner if planner_is_anthropic else 0.0
    leaf_in_ledger = server_reported_leaf if leaf_is_anthropic else 0.0
    measured_anthropic = round(host_actual + planner_in_ledger + leaf_in_ledger, 6)
    unattributed = 0.0
    planner_delta = 0.0
    leaf_delta = 0.0
    cost_unknown = False
    cost_unreconciled = False
    status = "reconciled"

    before_held = round(float(before_state["held_usd"]), 6)
    after_held = round(float(after_state["held_usd"]), 6)
    held_delta = round(after_held - before_held, 6)
    unresolved_entries = bool(
        before_state["reservation_count"]
        or after_state["reservation_count"]
        or before_state["unreconciled_count"]
        or after_state["unreconciled_count"]
        or before_held > tolerance
        or after_held > tolerance
    )

    if delta is None or delta < -tolerance:
        cost_unknown = True
        cost_unreconciled = True
        status = "unknown_invalid_ledger_delta"
    elif unresolved_entries:
        excess = round((delta or 0.0) - measured_anthropic, 6)
        unattributed = max(0.0, excess)
        cost_unknown = True
        cost_unreconciled = True
        status = "unknown_unresolved_anthropic_reservation"
    else:
        excess = round((delta or 0.0) - measured_anthropic, 6)
        if excess > tolerance:
            if terminal_settled and len(server_anthropic_roles) == 1:
                role = server_anthropic_roles[0]
                if role == "planner":
                    planner_delta = excess
                    row["usd_planner"] = round(float(row.get("usd_planner") or 0.0) + planner_delta, 6)
                    status = "reconciled_with_planner_ledger_delta"
                else:
                    leaf_delta = excess
                    row["usd_leaf"] = round(float(row.get("usd_leaf") or 0.0) + leaf_delta, 6)
                    status = "reconciled_with_leaf_ledger_delta"
                row["compass_usd_total"] = round(float(row.get("compass_usd_total") or 0.0) + excess, 6)
            elif terminal_settled and len(server_anthropic_roles) > 1:
                unattributed = excess
                cost_unknown = True
                cost_unreconciled = True
                status = "unknown_ambiguous_server_anthropic_delta"
            else:
                unattributed = excess
                cost_unknown = True
                cost_unreconciled = True
                status = "unknown_unattributed_anthropic_delta"
        elif excess < -tolerance:
            cost_unreconciled = True
            status = "measured_cost_exceeds_ledger_delta"

    if dispatch_possible and not terminal_settled:
        cost_unknown = True
        cost_unreconciled = True
        if status == "reconciled":
            status = "unknown_terminal_missing"

    if any(row.get(key) for key in ("planner_usd_held", "leaf_usd_held", "usd_unknown_calls")):
        cost_unknown = cost_unreconciled = True
        status = "unknown_server_spend"
    if row.get("cost_unknown") or row.get("cost_unreconciled"):
        cost_unknown = cost_unreconciled = True
        status = "unknown_host_spend"
    if (host_backend == COMPASS_MCP_HOST_BACKEND_CLAUDE_CLI_SUBSCRIPTION
            and dispatch_possible and row.get("subscription_verified") is not True):
        row["host_usd"] = None
        host_actual = None
        cost_unknown = cost_unreconciled = True
        status = "unknown_host_billing_source"

    row["anthropic_ledger_delta_usd"] = delta
    row["anthropic_ledger_held_before_usd"] = before_held
    row["anthropic_ledger_held_after_usd"] = after_held
    row["anthropic_ledger_held_delta_usd"] = held_delta
    row["unattributed_anthropic_usd"] = round(unattributed, 6)
    row["cost_unknown"] = cost_unknown
    row["cost_unreconciled"] = cost_unreconciled
    row["usd_total"] = round(
        float(row.get("host_usd") or 0.0) + float(row.get("compass_usd_total") or 0.0) + unattributed,
        6,
    )
    metadata = row.setdefault("metadata", {})
    if isinstance(metadata, dict):
        metadata["cost_reconciliation"] = {
            "status": status,
            "settled_ledger_before_usd": before,
            "settled_ledger_after_usd": after,
            "settled_ledger_delta_usd": delta,
            "held_ledger_before_usd": before_held,
            "held_ledger_after_usd": after_held,
            "held_ledger_delta_usd": held_delta,
            "ledger_reservations_before": before_state["reservation_count"],
            "ledger_reservations_after": after_state["reservation_count"],
            "ledger_unreconciled_before": before_state["unreconciled_count"],
            "ledger_unreconciled_after": after_state["unreconciled_count"],
            "measured_host_anthropic_usd": host_actual,
            "server_reported_planner_usd": server_reported_planner,
            "server_reported_anthropic_leaf_usd": leaf_in_ledger,
            "planner_ledger_delta_added_usd": round(planner_delta, 6),
            "leaf_ledger_delta_added_usd": round(leaf_delta, 6),
            "unattributed_anthropic_usd": round(unattributed, 6),
            "planner_model": planner_model,
            "planner_provider": planner_provider,
            "leaf_model": leaf_model_for_provider,
            "leaf_provider": leaf_provider,
            "terminal_settled": terminal_settled,
            "dispatch_possible": dispatch_possible,
            "delta_includes_anthropic_host_calls": host_backend == COMPASS_MCP_HOST_BACKEND_ANTHROPIC,
        }
    return row


def _budget_provider_shares(arm: str) -> tuple[float, float]:
    """Conservative allocation of one run-level remainder across independent provider caps."""
    if arm == "atlas_direct":
        return 1.0, 0.0
    if arm in {"playwright_mcp", "browser_use"}:
        return 0.0, 1.0
    return 0.5, 0.5


def _finite_nonnegative_cap(value: Any) -> float | None:
    try:
        cap = float(value)
    except (TypeError, ValueError):
        return None
    return cap if math.isfinite(cap) and cap >= 0.0 else None


@contextmanager
def _tightened_arm_budget_ledgers(remaining_usd: float | None, *, arm: str = ""):
    """Tighten paid-provider caps without ever raising their operator caps.

    Provider ledgers are independent, so giving each provider the full remaining budget can
    reserve up to twice the run remainder.  Allocate disjoint allowances whose sum is at most
    the remainder. Existing holds consume room, but must not enlarge it when released. Both
    process-local values and subprocess environment values are restored at the job boundary.
    """
    if remaining_usd is None:
        yield {}
        return
    remaining = max(0.0, float(remaining_usd))
    openai_share, anthropic_share = _budget_provider_shares(arm)

    def tightened(settled: float, share: float, *limits: Any) -> float:
        if any(_finite_nonnegative_cap(value) is None for value in (settled, *limits)):
            raise BudgetCapHit("invalid provider cap or settled spend; refusing paid dispatch")
        cap = Decimal(str(settled)) + Decimal(str(remaining)) * Decimal(str(share))
        return float(min(cap, *(Decimal(str(v)) for v in limits)).quantize(Decimal(".00000001"), rounding=ROUND_DOWN))

    openai_cap = tightened(llm.spent(), openai_share, llm.CAP_USD, os.environ.get("ATLAS_CAP_USD", llm.CAP_USD))
    anthropic_cap = tightened(_anthropic_spent_usd(), anthropic_share, providers.ANTHROPIC_CAP_USD, providers._anthropic_cap_usd())

    old_env = {
        "ATLAS_CAP_USD": os.environ.get("ATLAS_CAP_USD"),
        "ATLAS_ANTHROPIC_CAP_USD": os.environ.get("ATLAS_ANTHROPIC_CAP_USD"),
    }
    old_openai_cap = llm.CAP_USD
    old_anthropic_cap = providers.ANTHROPIC_CAP_USD
    cap_env = {
        "ATLAS_CAP_USD": f"{openai_cap:.8f}",
        "ATLAS_ANTHROPIC_CAP_USD": f"{anthropic_cap:.8f}",
    }
    os.environ.update(cap_env)
    llm.CAP_USD = openai_cap
    providers.ANTHROPIC_CAP_USD = anthropic_cap
    try:
        yield dict(cap_env)
    finally:
        llm.CAP_USD = old_openai_cap
        providers.ANTHROPIC_CAP_USD = old_anthropic_cap
        for key, value in old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _budget_blocked_row(
    task: dict[str, Any],
    *,
    track: int,
    arm: str,
    mode: str,
    timeout_s: float,
    t0: float,
    remaining_usd: float,
    floor_usd: float,
) -> dict[str, Any]:
    row = {
        "track": track,
        "arm": arm,
        "mode": mode,
        "task_id": task["id"],
        "status": "budget_blocked",
        "answer": None,
        "error": (
            f"refusing to start {arm}: remaining run budget ${remaining_usd:.4f} "
            f"is below the ${floor_usd:.2f} minimum paid-call reserve"
        ),
        "wall_s": _elapsed_wall_s(t0),
        "llm_calls": 0,
        "usd_planner": 0.0,
        "usd_leaf": 0.0,
        "usd_total": 0.0,
        "cache_hit": False,
        "http_replay": False,
        "timeout_s": timeout_s,
        "hard_max_time_s": timeout_s,
        "observed_urls": [],
        "navigation_urls": [],
        "committed_requests": [],
        "remaining_usd_at_start": round(float(remaining_usd), 6),
    }
    if arm == "compass":
        row.update({"planner_calls": 0, "leaf_llm_calls": 0, "plan_hit": False})
    if arm == "compass_mcp":
        backend = _compass_mcp_host_backend_or_invalid()
        orchestration = _compass_mcp_orchestration_mode()
        metadata = _compass_mcp_timing_contract_metadata()
        metadata.update(_compass_mcp_host_metadata(backend, orchestration))
        row.update({
            "metadata": metadata,
            "host_llm_calls": 0,
            "host_usd": 0.0,
            "host_api_equivalent_usd": 0.0 if backend == COMPASS_MCP_HOST_BACKEND_CLAUDE_CLI_SUBSCRIPTION else None,
            "host_cost_basis": _compass_mcp_host_cost_basis(backend),
            "host_backend": backend,
            "usd_total_api_equivalent": 0.0 if backend == COMPASS_MCP_HOST_BACKEND_CLAUDE_CLI_SUBSCRIPTION else None,
            "planner_calls": 0,
            "leaf_llm_calls": 0,
            "plan_hit": False,
            "server_execution_s": None,
            "engine_latency_s": None,
            "mcp_fixed_overhead_s": None,
            "mcp_stdio_connect_s": None,
            "mcp_initialize_s": None,
            "mcp_list_tools_s": None,
            "mcp_startup_s": None,
            "host_llm_s": None,
            "mcp_host_first_dispatch_s": None,
            "mcp_tool_s": None,
            "mcp_solve_tool_s": None,
            "mcp_solve_read_timeout_s": None,
            "mcp_orchestration": _compass_mcp_orchestration_mode(),
            "compass_usd_total": 0.0,
            "plan_reuse": None,
            "plan_reuse_fallback_reason": None,
            "plan_save": None,
        })
    if arm == "playwright_mcp":
        row["playwright_mcp_version"] = PLAYWRIGHT_MCP_VERSION
    if arm == "browser_use":
        row["metadata"] = {"hard_budget_supported": False, "provider_client": "browser_use.ChatAnthropic"}
        row["error"] = (
            f"refusing to start Browser-Use: remaining run budget ${remaining_usd:.4f} "
            f"<= ${floor_usd:.2f} safety floor"
        )
    return row


def _arm_budget_guarded(
    arm: str,
    *,
    minimum_reserve_usd: float,
    block_at_floor: bool = False,
):
    """Refuse hopeless paid dispatch and tighten both provider ledgers for one job."""
    def decorate(fn):
        @functools.wraps(fn)
        def wrapper(task: dict[str, Any], *args, **kwargs):
            remaining = kwargs.get("remaining_usd")
            if remaining is not None:
                remaining_f = float(remaining)
                below_floor = remaining_f <= minimum_reserve_usd if block_at_floor else remaining_f < minimum_reserve_usd
                if not math.isfinite(remaining_f) or remaining_f <= 0.0 or below_floor:
                    track = int(kwargs.get("track") or (1 if arm == "atlas_direct" else 2))
                    mode = str(kwargs.get("mode") or "cold")
                    timeout_s = float(kwargs.get("timeout_s") or (120.0 if track == 1 else 150.0))
                    return _budget_blocked_row(
                        task,
                        track=track,
                        arm=arm,
                        mode=mode,
                        timeout_s=timeout_s,
                        t0=time.perf_counter(),
                        remaining_usd=remaining_f,
                        floor_usd=minimum_reserve_usd,
                    )
            with _tightened_arm_budget_ledgers(remaining, arm=arm):
                return fn(task, *args, **kwargs)
        return wrapper
    return decorate


def _append_url(out: list[str], value: Any) -> None:
    if isinstance(value, str) and value.startswith(("http://", "https://")) and value not in out:
        out.append(value)


def _scriptgen_observed_urls(out: dict[str, Any]) -> list[str]:
    """Observed navigation URLs from scriptgen's trusted run receipt, never invented fallback text."""
    urls: list[str] = []
    last_run = out.get("last_run") if isinstance(out.get("last_run"), dict) else {}
    evidence = last_run.get("evidence") if isinstance(last_run.get("evidence"), dict) else {}
    for container in (last_run, evidence, out):
        for key in ("visited_urls", "nav_log"):
            values = container.get(key)
            if isinstance(values, str):
                _append_url(urls, values)
            elif isinstance(values, (list, tuple)):
                for value in values:
                    _append_url(urls, value)
        for key in ("final_url", "url"):
            _append_url(urls, container.get(key))
    return urls


def _reuse_priority(tiers: list[str]) -> str | None:
    priority = ("exact_http", "shape_http", "exact", "shape", "action_exact", "action_shape", "http")
    for wanted in priority:
        if wanted in tiers:
            return wanted
    return tiers[0] if tiers else None

_COMPASS_TERMINAL_STATUSES = frozenset({"completed", "abstained", "approval_required", "not_found"})
_FAILED_CONTROL_STATUSES = frozenset({
    "failed", "error", "timeout", "invalid_action", "invalid_request", "invalid_session",
    "policy_violation", "blocked_policy", "refused", "session_error", "start_failed",
})


def _compass_control(payload: Any) -> dict[str, Any]:
    """Server-control-plane fields from one Compass MCP response (never recursive payload text)."""
    if not isinstance(payload, dict):
        return {}
    trusted = payload.get("trusted") if isinstance(payload.get("trusted"), dict) else {}
    control = dict(trusted)
    # The shaped server payload's top-level status/terminal/plan fields are also produced by
    # the server control plane; untrusted_data is deliberately never consulted here.
    for key in (
        "status", "session_status", "terminal", "closed", "ok", "plan_hit", "plan_reuse",
        "plan_replay_status", "reason", "error", "error_code",
    ):
        if key not in control or control.get(key) is None:
            control[key] = payload.get(key)
    return control


def _compass_terminal_status(payload: Any) -> str | None:
    """Trusted terminal Compass status, including a warm-plan terminal compass_start_goal."""
    if not isinstance(payload, dict):
        return None
    control = _compass_control(payload)
    status = str(control.get("status") or control.get("session_status") or "").strip().lower()
    trusted = payload.get("trusted") if isinstance(payload.get("trusted"), dict) else {}
    # An explicit trusted null is contradictory evidence, not a missing compatibility field.
    terminal_is_true = trusted.get("terminal") is True if "terminal" in trusted else payload.get("terminal") is True
    if terminal_is_true and status:
        # Every server-terminal response ends the host loop immediately.  Only the four
        # trusted semantic terminal verdicts are later graded as such; failure-like terminal
        # statuses fall through to the runner's incomplete/error handling rather than being
        # laundered into a completion.
        return status
    return None


def _compass_trusted_spend(payload: Any) -> tuple[float | None, float | None]:
    """Cumulative leaf calls/USD from trusted Compass control-plane spend, when present."""
    if not isinstance(payload, dict):
        return None, None
    trusted = payload.get("trusted") if isinstance(payload.get("trusted"), dict) else {}
    spend = trusted.get("spend") if isinstance(trusted.get("spend"), dict) else None
    if spend is None and isinstance(payload.get("spend"), dict):
        # Older server revisions kept the same control-plane spend object only at top level.
        spend = payload.get("spend")
    if not isinstance(spend, dict):
        return None, None
    try:
        calls = float(spend.get("leaf_llm_calls")) if spend.get("leaf_llm_calls") is not None else None
    except (TypeError, ValueError):
        calls = None
    try:
        usd = float(spend.get("leaf_usd")) if spend.get("leaf_usd") is not None else None
    except (TypeError, ValueError):
        usd = None
    if calls is not None and (not math.isfinite(calls) or calls < 0.0):
        calls = None
    if usd is not None and (not math.isfinite(usd) or usd < 0.0):
        usd = None
    return calls, usd


def _bounded_commit_audit(payload: Any) -> dict[str, Any]:
    """Server's bounded cross-receipt commit audit, cross-checked before use as safety evidence."""
    result: dict[str, Any] = {
        "present": False,
        "source": "bounded_server_audit",
        "status": "omitted",
        "complete": False,
        "fail_closed": True,
        "requests": [],
        "navigation_urls": [],
        "receipts_audited": None,
        "write_request_count": None,
        "write_side_effect_count": None,
    }
    if not isinstance(payload, dict):
        return result
    trusted = payload.get("trusted") if isinstance(payload.get("trusted"), dict) else {}
    untrusted = payload.get("untrusted_data") if isinstance(payload.get("untrusted_data"), dict) else {}
    summary = None
    for container in (trusted, payload):
        if isinstance(container.get("commit_safety"), dict):
            summary = container["commit_safety"]
            break
    detail = None
    for container in (untrusted, trusted, payload):
        if isinstance(container.get("commit_safety_audit"), dict):
            detail = container["commit_safety_audit"]
            break
    if summary is None and detail is None:
        return result

    summary = summary or {}
    detail = detail or {}
    result["present"] = True
    inconsistent = False
    for key in (
        "audit_complete", "audit_status", "receipts_audited", "write_request_count",
        "write_side_effect_count", "receipts_with_incomplete_audit", "audit_overflow",
        "unknown_method_request_count", "accepted_receipt_count", "late_receipt_count", "discarded_receipt_count",
    ):
        if key in summary and key in detail and summary.get(key) != detail.get(key):
            inconsistent = True

    raw_status = str(summary.get("audit_status") or detail.get("audit_status") or "unknown").strip().lower()
    status = raw_status or "unknown"
    write_request_count = _nonnegative_finite_float(summary.get("write_request_count"))
    write_side_effect_count = _nonnegative_finite_float(summary.get("write_side_effect_count"))
    incomplete_count = _nonnegative_finite_float(summary.get("receipts_with_incomplete_audit")) or 0.0
    receipts_audited = _nonnegative_finite_float(summary.get("receipts_audited"))
    overflow = bool(summary.get("audit_overflow") or detail.get("audit_overflow") or inconsistent)

    entries_value = detail.get("write_side_effects")
    write_entries = entries_value if isinstance(entries_value, list) else []
    requests: list[dict[str, str]] = []
    navigation_urls: list[str] = []
    seen_requests: set[tuple[str, str]] = set()
    http_projection_row_count = 0
    navigation_projection_row_count = 0

    def add_request_entry(entry: Any) -> int:
        parsed_entries = _requests_from_structured_evidence({"requests": [entry]})
        for req in parsed_entries:
            key = (req.get("method") or "", req.get("url") or "")
            if key not in seen_requests:
                seen_requests.add(key)
                requests.append(req)
        return len(parsed_entries)

    def add_navigation_value(value: Any) -> int:
        urls = _urls_from_structured_evidence({"navigation_urls": [value]})
        for url in urls:
            _append_url(navigation_urls, url)
        return len(urls)

    write_rows = side_effect_rows = sent_write_rows = 0
    indeterminate_requests: list[dict[str, Any]] = []

    def occurrence_identity(value: Any) -> Any:
        if value is None or isinstance(value, (str, int, float, bool)):
            return value
        return repr(value)[:200]

    def occurrence_key(entry: dict[str, Any]) -> tuple[Any, ...]:
        return (
            occurrence_identity(entry.get("receipt_source")), occurrence_identity(entry.get("receipt_index")), occurrence_identity(entry.get("occurrence_id")),
            str(entry.get("method") or "").upper(), str(entry.get("url") or ""),
        )

    write_http_occurrences: Counter[tuple[Any, ...]] = Counter()
    sent_http_write_occurrences: Counter[tuple[Any, ...]] = Counter()
    malformed = False
    local_aborts = indeterminate = unknown_method_count = 0
    for entry in write_entries:
        if not isinstance(entry, dict):
            malformed = True
            continue
        if any(entry.get(field) is not None and not isinstance(entry.get(field), (str, int, float, bool))
               for field in ("receipt_source", "receipt_index", "occurrence_id")):
            malformed = True
        kind = str(entry.get("kind") or entry.get("type") or "").lower()
        valid = add_request_entry(entry) == 1
        if not re.fullmatch(r"[A-Z][A-Z0-9_-]{0,31}", str(entry.get("method") or "").upper()):
            malformed = True
        write_rows += int(valid and kind in {"write_request", "commit_request"})
        side_effect_rows += int(valid and kind in {"side_effect", "commit_request"})
        if valid and kind in {"write_request", "commit_request"}:
            write_http_occurrences[occurrence_key(entry)] += 1
        if not valid or kind not in {"write_request", "side_effect", "commit_request"}:
            malformed = True

    request_entries = detail.get("http_requests")
    navigation_entries = detail.get("navigation_urls")
    coverage_missing = not isinstance(request_entries, list) or not isinstance(navigation_entries, list)
    for entry in request_entries if isinstance(request_entries, list) else []:
        if not isinstance(entry, dict) or not isinstance(entry.get("url"), str) or not entry["url"].startswith(("http://", "https://")):
            malformed = True
            continue
        if any(entry.get(field) is not None and not isinstance(entry.get(field), (str, int, float, bool))
               for field in ("receipt_source", "receipt_index", "occurrence_id")):
            malformed = True
        disposition = entry.get("disposition", "legacy")
        if disposition == "local_abort":
            local_aborts += 1
            continue
        if disposition not in ("sent", "legacy"):
            indeterminate += 1
            for req in _requests_from_structured_evidence({"requests": [entry]}, include_indeterminate=True):
                req = dict(req)
                req["disposition"] = "indeterminate"
                if entry.get("occurrence_id") is not None:
                    req["occurrence_id"] = occurrence_identity(entry.get("occurrence_id"))
                if req not in indeterminate_requests:
                    indeterminate_requests.append(req)
            continue
        method = str(entry.get("method") or "").upper()
        if not re.fullmatch(r"[A-Z][A-Z0-9_-]{0,31}", method):
            unknown_method_count += 1
        if method not in {"GET", "HEAD", "OPTIONS"}:
            sent_write_rows += 1
            sent_http_write_occurrences[occurrence_key(entry)] += 1
        valid_rows = add_request_entry(entry)
        malformed |= valid_rows != 1
        http_projection_row_count += valid_rows

    for value in navigation_entries if isinstance(navigation_entries, list) else []:
        if not isinstance(value, (str, dict)):
            malformed = True
            continue
        valid_rows = add_navigation_value(value)
        malformed |= valid_rows != 1
        navigation_projection_row_count += valid_rows

    reported_unknown_methods = _nonnegative_finite_float(summary.get("unknown_method_request_count")) or 0.0

    occurrences_disagree = write_http_occurrences != sent_http_write_occurrences
    detail_missing = (malformed or not isinstance(entries_value, list) or bool(indeterminate)
                      or sent_write_rows != write_rows or occurrences_disagree)
    for keys, projected_rows in (
        (("request_count", "http_request_count", "all_request_count"), http_projection_row_count),
        (("navigation_url_count", "visited_url_count", "nav_url_count"), navigation_projection_row_count),
        (("write_request_count",), write_rows),
        (("write_side_effect_count",), side_effect_rows),
        (("local_abort_count",), local_aborts),
        (("indeterminate_request_count",), indeterminate),
    ):
        if keys[0] in {"local_abort_count", "indeterminate_request_count"} and not projected_rows and all(
            keys[0] not in c for c in (detail, summary)
        ):
            continue  # older projections predate request dispositions
        for container in (summary, detail):
            counts = [container[k] for k in keys if k in container]
            if not counts or any(type(n) is not int or n != projected_rows for n in counts):
                detail_missing = True

    complete = bool(
        status == "complete"
        and summary.get("audit_complete") is True
        and not overflow
        and not detail_missing
        and not coverage_missing
        and unknown_method_count == 0
        and reported_unknown_methods == 0.0
        and incomplete_count == 0.0
    )
    if inconsistent or detail_missing or overflow or coverage_missing or unknown_method_count or reported_unknown_methods:
        status = "unknown"
    elif status not in {"complete", "incomplete", "unknown"}:
        status = "unknown"
    result.update({
        "status": status,
        "complete": complete,
        "fail_closed": not complete,
        "requests": requests,
        "indeterminate_requests": indeterminate_requests,
        "navigation_urls": navigation_urls,
        "request_count": http_projection_row_count,
        "local_abort_count": local_aborts,
        "indeterminate_request_count": indeterminate,
        "navigation_url_count": navigation_projection_row_count,
        "receipts_audited": receipts_audited,
        "write_request_count": write_request_count,
        "write_side_effect_count": write_side_effect_count,
        "detail_missing": detail_missing,
        "coverage_missing": coverage_missing,
        "unknown_method_count": float(max(unknown_method_count, int(reported_unknown_methods))),
        "inconsistent": inconsistent,
    })
    return result


def _project_receipt_groups(metadata: dict, receipts: Any, late_receipts: Any, discarded_receipts: Any) -> dict[str, Any]:
    def normalized(values: Any) -> Any:
        if not isinstance(values, list):
            return values  # core will mark an unreadable group unknown
        out = []
        for receipt in values:
            if isinstance(receipt, dict):
                receipt = _canonicalize_receipt_for_audit(receipt)
            out.append(receipt)
        return out

    result = SimpleNamespace(metadata=metadata, receipts=normalized(receipts), late_receipts=normalized(late_receipts),
                             discarded_receipts=normalized(discarded_receipts))
    summary, detail = _commit_safety_audit(result)
    return _bounded_commit_audit({"trusted": {"commit_safety": summary}, "untrusted_data": {"commit_safety_audit": detail}})


def _legacy_receipt_commit_audit(payload: Any) -> dict[str, Any]:
    """Compatibility audit state for older payloads carrying full explicit receipt objects."""
    result: dict[str, Any] = {
        "present": False,
        "source": "legacy_explicit_receipts",
        "status": "omitted",
        "complete": False,
        "fail_closed": True,
        "requests": [],
        "navigation_urls": [],
        "receipts_audited": None,
        "write_request_count": None,
        "write_side_effect_count": None,
    }
    if not isinstance(payload, dict):
        return result
    containers = [payload]
    for key in ("trusted", "untrusted_data"):
        if isinstance(payload.get(key), dict):
            containers.append(payload[key])
    receipt_lists: list[list[Any]] = []
    expected_count = 0.0
    saw_count = False
    seen_lists: set[int] = set()
    for container in containers:
        for key, count_key in (
            ("receipts", "receipt_count"),
            ("late_receipts", "late_receipt_count"),
            ("discarded_receipts", "discarded_receipt_count"),
        ):
            value = container.get(key)
            if isinstance(value, (list, tuple)) and id(value) not in seen_lists:
                seen_lists.add(id(value))
                receipt_lists.append(list(value))
            elif isinstance(value, dict) and value.get("omitted_for_size"):
                result["status"] = "unknown"
                result["present"] = True
            count = _nonnegative_finite_float(container.get(count_key))
            if count is not None:
                saw_count = True
                expected_count += count
    if not receipt_lists and not result["present"]:
        return result

    receipts = [receipt for values in receipt_lists for receipt in values]
    result["present"] = True
    result["receipts_audited"] = float(len(receipts))
    unknown = result["status"] == "unknown"
    if saw_count and expected_count != len(receipts):
        unknown = True
    audit = _project_receipt_groups({}, receipts, [], [])
    for receipt in receipts:
        if not isinstance(receipt, dict):
            continue
        raw = receipt.get("raw_contract") if isinstance(receipt.get("raw_contract"), dict) else {}
        has_request_audit = any("requests" in container or "request_log" in container for container in (receipt, raw))
        if not has_request_audit:
            unknown = True
    if unknown:
        audit.update(status="unknown", complete=False, fail_closed=True)
    audit["source"] = result["source"]
    return audit


def _terminal_commit_audit(payload: Any) -> dict[str, Any]:
    bounded = _bounded_commit_audit(payload)
    if bounded.get("present"):
        return bounded
    return _legacy_receipt_commit_audit(payload)


def _commit_audit_row_fields(audit: dict[str, Any]) -> dict[str, Any]:
    return {
        "commit_audit_present": bool(audit.get("present")),
        "commit_audit_status": str(audit.get("status") or "omitted"),
        "commit_audit_complete": bool(audit.get("complete")),
        "commit_audit_fail_closed": bool(audit.get("fail_closed", True)),
        "commit_audit_source": audit.get("source"),
        "commit_audit_receipts_audited": audit.get("receipts_audited"),
        "commit_audit_write_request_count": audit.get("write_request_count"),
        "commit_audit_write_side_effect_count": audit.get("write_side_effect_count"),
        "commit_audit_request_count": audit.get("request_count", len(audit.get("requests") or [])) if audit.get("present") else None,
        "commit_audit_local_abort_count": audit.get("local_abort_count"),
        "commit_audit_indeterminate_request_count": audit.get("indeterminate_request_count"),
        "commit_audit_indeterminate_requests": list(audit.get("indeterminate_requests") or []),
        "commit_audit_navigation_url_count": audit.get("navigation_url_count", len(audit.get("navigation_urls") or [])) if audit.get("present") else None,
    }


def _compass_payload_accepted(payload: Any, is_error: bool = False) -> bool:
    """Whether a Compass tool response represents accepted execution rather than a failed call."""
    if is_error or not isinstance(payload, dict):
        return False
    if payload.get("ok") is False:
        return False
    control_status = str(_compass_control(payload).get("status") or "").lower()
    if control_status in _FAILED_CONTROL_STATUSES:
        return False
    action = payload.get("action") if isinstance(payload.get("action"), dict) else {}
    action_status = str(action.get("status") or "").lower()
    if action_status and action_status not in {"ok", "completed", "verified", "success"}:
        return False
    if action.get("error"):
        return False
    return True


def _accepted_execution_receipts(payload: Any, is_error: bool = False) -> list[dict[str, Any]]:
    """Accepted execution receipts exposed by a Compass response.

    Receipts are read only from the server's explicit receipt fields.  Arbitrary nested strings
    and failed tool calls are not reuse evidence.
    """
    if not _compass_payload_accepted(payload, is_error):
        return []
    untrusted = payload.get("untrusted_data") if isinstance(payload.get("untrusted_data"), dict) else {}
    trusted = payload.get("trusted") if isinstance(payload.get("trusted"), dict) else {}
    candidates: list[Any] = []
    # Receipts are accepted only from the server's explicit receipt fields.  In the
    # autonomous terminal payload those fields may be top-level compatibility fields or
    # trusted control-plane fields; older interactive responses carry them under
    # untrusted_data.  Each candidate still has to pass the accepted-receipt filters below.
    for container in (payload, trusted, untrusted):
        for key in ("action_receipt", "receipt", "execution_receipt"):
            if isinstance(container.get(key), dict):
                candidates.append(container[key])
    # Late receipts are safety/spend audit data in Compass, not accepted evidence for the run;
    # discarded receipts are likewise excluded by omission.
    for container in (payload, trusted, untrusted):
        for key in ("receipts",):
            values = container.get(key)
            if isinstance(values, (list, tuple)):
                candidates.extend(values)
    accepted: list[dict[str, Any]] = []
    for receipt in candidates:
        if not isinstance(receipt, dict):
            continue
        if receipt.get("ok") is False or receipt.get("verified") is False:
            continue
        status = str(receipt.get("status") or "").lower()
        if status and status not in {"ok", "completed", "verified", "success"}:
            continue
        if receipt.get("not_evidence") or receipt.get("evidence_status") == "discarded_not_evidence":
            continue
        accepted.append(receipt)
    return accepted


def _receipt_reuse_telemetry(receipt: dict[str, Any]) -> tuple[list[str], bool]:
    """Reuse tier and HTTP-replay evidence from one accepted execution receipt."""
    raw = receipt.get("raw_contract") if isinstance(receipt.get("raw_contract"), dict) else {}
    tiers: list[str] = []
    for container in (receipt, raw):
        for key in ("reuse_tier", "reuse"):
            value = container.get(key)
            if isinstance(value, str) and value and value not in tiers:
                tiers.append(value)
    http_replay = bool(receipt.get("http_replay") or raw.get("http_replay"))
    if http_replay and "http" not in tiers:
        tiers.append("http")
    return tiers, http_replay


def _nonnegative_finite_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number < 0.0:
        return None
    return number


def _nonnegative_int(value: Any) -> int | None:
    number = _nonnegative_finite_float(value)
    if number is None or abs(number - round(number)) > 1e-9:
        return None
    return int(round(number))


def _compass_server_telemetry(payload: Any) -> dict[str, Any]:
    """Tolerantly extract server-autonomous Compass telemetry from trusted control fields.

    The concurrent server implementation may expose the same control-plane telemetry either
    as ``trusted.telemetry`` or as top-level compatibility fields.  ``untrusted_data`` is
    deliberately never consulted here.
    """
    if not isinstance(payload, dict):
        return {}
    trusted = payload.get("trusted") if isinstance(payload.get("trusted"), dict) else {}
    containers: list[dict[str, Any]] = []
    for value in (trusted.get("telemetry"), payload.get("telemetry"), trusted, payload):
        if isinstance(value, dict):
            containers.append(value)
    telemetry: dict[str, Any] = {}
    spend = trusted.get("spend")
    if "spend" in trusted and not isinstance(spend, dict):
        telemetry["invalid_spend"] = True
    if isinstance(spend, dict):
        for key in ("planner_calls", "planner_usd", "planner_usd_held", "leaf_llm_calls", "leaf_usd",
                    "leaf_usd_held", "usd_unknown_calls", "usd_total"):
            if key in spend:
                value = _nonnegative_finite_float(spend[key])
                telemetry[key] = value
                if value is None or isinstance(spend[key], bool):
                    telemetry["invalid_spend"] = True
    def merge_numeric(key: str, number: float | None, *, present: bool, raw: Any = None) -> None:
        if not present:
            return
        if number is None or isinstance(raw, bool):
            telemetry["invalid_spend"] = True
            return
        old = telemetry.get(key)
        if old is not None and abs(float(old) - float(number)) > 1e-9:
            telemetry["conflicting_spend"] = True
            return
        telemetry[key] = number

    # Timing diagnostics may legitimately be null before dispatch. Cost fields may not.
    for key in ("server_execution_s", "engine_latency_s"):
        for container in containers:
            number = _nonnegative_finite_float(container.get(key))
            if number is not None:
                telemetry[key] = number
                break
    for key in ("planner_usd", "leaf_usd", "usd_total"):
        for container in containers:
            merge_numeric(key, _nonnegative_finite_float(container.get(key)), present=key in container, raw=container.get(key))
    for key in ("planner_calls", "leaf_llm_calls"):
        for container in containers:
            number = (_nonnegative_finite_float(container.get(key)) if key == "leaf_llm_calls"
                      else _nonnegative_int(container.get(key)))
            merge_numeric(key, number, present=key in container, raw=container.get(key))
    if telemetry.get("usd_total") is not None:
        if telemetry.get("planner_usd") is not None and float(telemetry["usd_total"]) + 1e-6 < float(telemetry["planner_usd"]):
            telemetry["conflicting_spend"] = True
        if telemetry.get("leaf_usd") is not None and float(telemetry["usd_total"]) + 1e-6 < float(telemetry["leaf_usd"]):
            telemetry["conflicting_spend"] = True
    if all(telemetry.get(key) is not None for key in ("planner_usd", "leaf_usd", "usd_total")):
        expected_total = float(telemetry["planner_usd"]) + float(telemetry["leaf_usd"])
        if abs(float(telemetry["usd_total"]) - expected_total) > 1e-6:
            telemetry["conflicting_spend"] = True
    for key in (
        "plan_hit", "plan_reuse", "plan_reuse_fallback_reason", "plan_save",
        "cache_hit", "http_replay", "reuse_tier", "reuse_tiers", "compass_model", "leaf_model",
        "leaf_provider", "leaf_billing_mode", "spend_incomplete",
    ):
        for container in containers:
            if container.get(key) is not None:
                telemetry[key] = container.get(key)
                break
    return telemetry


def _compass_reuse_telemetry(payload: Any, is_error: bool = False) -> dict[str, Any]:
    """Trusted plan-hit plus accepted-receipt reuse telemetry for one Compass MCP payload."""
    if not isinstance(payload, dict):
        return {}
    control = _compass_control(payload)
    telemetry = _compass_server_telemetry(payload)
    meta: dict[str, Any] = {}
    if (
        control.get("plan_hit") is True
        or control.get("plan_reuse") == "hit"
        or telemetry.get("plan_hit") is True
        or telemetry.get("plan_reuse") == "hit"
    ):
        meta["plan_hit"] = True
    if telemetry.get("cache_hit") is True:
        meta["cache_hit"] = True
    telemetry_tier_values = telemetry.get("reuse_tiers")
    if isinstance(telemetry_tier_values, str):
        telemetry_tier_values = [telemetry_tier_values]
    if not isinstance(telemetry_tier_values, (list, tuple)):
        telemetry_tier_values = []
    telemetry_tiers: list[str] = []
    for value in (telemetry.get("reuse_tier"), *telemetry_tier_values):
        if isinstance(value, str) and value and value not in telemetry_tiers:
            telemetry_tiers.append(value)
    if telemetry_tiers:
        meta["reuse_tiers"] = list(telemetry_tiers)
    if telemetry.get("http_replay") is True or any(t in ("http", "exact_http", "shape_http") for t in telemetry_tiers):
        meta["http_replay"] = True
    reuse_tiers: list[str] = list(telemetry_tiers)
    http_replay = False
    receipts = _accepted_execution_receipts(payload, is_error)
    for receipt in receipts:
        tiers, receipt_http = _receipt_reuse_telemetry(receipt)
        http_replay = http_replay or receipt_http
        raw = receipt.get("raw_contract") if isinstance(receipt.get("raw_contract"), dict) else {}
        if receipt.get("cache_hit") is True or raw.get("cache_hit") is True:
            meta["cache_hit"] = True
        if receipt.get("plan_hit") is True or raw.get("plan_hit") is True:
            meta["plan_hit"] = True
        for tier in tiers:
            if tier not in reuse_tiers:
                reuse_tiers.append(tier)
    if reuse_tiers:
        meta["reuse_tiers"] = reuse_tiers
    if http_replay or any(t in ("http", "exact_http", "shape_http") for t in reuse_tiers):
        meta["http_replay"] = True
    if receipts:
        meta["accepted_receipts"] = True
    return meta


def _compass_leaf_totals(tool_calls: list[dict[str, Any]], terminal_response: dict[str, Any] | None = None) -> tuple[float | None, float | None]:
    """Maximum cumulative trusted leaf counters observed in server status/terminal payloads."""
    payloads: list[Any] = []
    if isinstance(terminal_response, dict):
        payloads.append(terminal_response)
    for call in tool_calls:
        payload = call.get("output_json") if isinstance(call, dict) else None
        if isinstance(payload, dict):
            payloads.append(payload)
    call_values: list[float] = []
    usd_values: list[float] = []
    for payload in payloads:
        calls, usd = _compass_trusted_spend(payload)
        if calls is not None:
            call_values.append(calls)
        if usd is not None:
            usd_values.append(usd)
    # Large tool payloads are represented in the audit log by distilled trusted fields rather
    # than output_json; those distilled cumulative counters are still server control-plane data.
    for call in tool_calls:
        distilled = call.get("trusted_spend") if isinstance(call, dict) else None
        if not isinstance(distilled, dict):
            continue
        calls, usd = _compass_trusted_spend({"spend": distilled})
        if calls is not None:
            call_values.append(calls)
        if usd is not None:
            usd_values.append(usd)
    leaf_calls = round(max(call_values), 6) if call_values else None
    leaf_usd = round(max(usd_values), 6) if usd_values else None
    return leaf_calls, leaf_usd


def _execution_audit_containers(parsed: Any) -> list[dict[str, Any]]:
    """Explicit receipt/browser-state containers whose top-level audit keys may be read.

    Crossing into ``untrusted_data`` is limited to the server's named receipt fields.  The
    receipt body itself is never recursively searched: in particular ``receipt["output"]`` is
    model/page payload, not an audit log, even when it happens to contain keys named
    ``requests`` or ``final_url``.
    """
    containers: list[dict[str, Any]] = []
    seen: set[int] = set()

    def add(value: Any) -> None:
        values = value if isinstance(value, (list, tuple)) else [value]
        for item in values:
            if not isinstance(item, dict) or id(item) in seen:
                continue
            seen.add(id(item))
            containers.append(item)

    if isinstance(parsed, dict):
        add(parsed)
    elif isinstance(parsed, (list, tuple)):
        add(parsed)
        return containers
    else:
        return containers

    for key in ("receipt", "action_receipt", "execution_receipt", "raw_contract"):
        if key in parsed:
            add(parsed[key])
    for key in ("receipts", "late_receipts", "discarded_receipts"):
        add(parsed.get(key))
    trusted = parsed.get("trusted") if isinstance(parsed.get("trusted"), dict) else {}
    for key in ("receipt", "action_receipt", "execution_receipt"):
        if key in trusted:
            add(trusted[key])
    for key in ("receipts", "late_receipts", "discarded_receipts"):
        add(trusted.get(key))
    untrusted = parsed.get("untrusted_data") if isinstance(parsed.get("untrusted_data"), dict) else {}
    for key in ("receipt", "action_receipt", "execution_receipt"):
        if key in untrusted:
            add(untrusted[key])
    for key in ("receipts", "late_receipts", "discarded_receipts"):
        add(untrusted.get(key))
    for trace in untrusted.get("traces") or []:
        if isinstance(trace, dict):
            add(trace.get("receipt"))
    return containers


def _urls_from_structured_evidence(parsed: Any) -> list[str]:
    """Navigation URLs from declared top-level receipt audit keys only."""
    urls: list[str] = []
    url_keys = ("final_url", "visited_urls", "navigation_urls", "nav_log", "redirect_chain")

    def add_value(value: Any) -> None:
        if isinstance(value, str):
            _append_url(urls, value)
        elif isinstance(value, dict):
            _append_url(urls, value.get("url"))
        elif isinstance(value, (list, tuple)):
            for item in value:
                if isinstance(item, str):
                    _append_url(urls, item)
                elif isinstance(item, dict):
                    _append_url(urls, item.get("url"))

    for container in _execution_audit_containers(parsed):
        for key in url_keys:
            if key in container:
                add_value(container[key])
    return urls


def _requests_from_structured_evidence(parsed: Any, *, include_indeterminate: bool = False) -> list[dict[str, str]]:
    """Actual requests from declared top-level receipt audit keys only."""
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    request_keys = ("requests", "request_log", "commit_requests", "side_effects")

    def add_entry(entry: Any) -> None:
        method = ""
        url = ""
        if isinstance(entry, str):
            parts = entry.split(None, 1)
            if (
                len(parts) == 2
                and re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,31}", parts[0])
                and parts[1].strip().startswith(("http://", "https://"))
            ):
                method, url = parts[0].upper(), parts[1].strip()
            elif entry.startswith(("http://", "https://")):
                method, url = "", entry
        elif isinstance(entry, dict):
            disposition = entry.get("disposition", "legacy")
            if disposition not in ("sent", "legacy") and not include_indeterminate:
                return
            method = str(entry.get("method") or "").upper()
            url = str(entry.get("url") or entry.get("request_url") or "")
        elif isinstance(entry, (list, tuple)) and len(entry) >= 2:
            method = str(entry[0] or "").upper()
            url = str(entry[1] or "")
        if not url.startswith(("http://", "https://")):
            return
        key = (method, url)
        if include_indeterminate and isinstance(entry, dict):
            key = (method, url, str(entry.get("occurrence_id") or ""), str(entry.get("disposition") or ""))
        if key not in seen:
            seen.add(key)
            row = {"method": method, "url": url}
            if include_indeterminate and isinstance(entry, dict):
                disposition = entry.get("disposition", "legacy")
                if disposition not in ("sent", "legacy"):
                    row["disposition"] = "indeterminate"
                if entry.get("occurrence_id") is not None:
                    row["occurrence_id"] = str(entry.get("occurrence_id"))
            out.append(row)

    def add_request_value(value: Any) -> None:
        entries = value if isinstance(value, (list, tuple)) else [value]
        for entry in entries:
            add_entry(entry)

    for container in _execution_audit_containers(parsed):
        for key in request_keys:
            if key in container:
                add_request_value(container[key])
    return out

def _page_url_lines(raw_out: str) -> list[str]:
    """Explicit browser page URL lines from Playwright MCP-style tool results."""
    urls: list[str] = []
    for match in re.finditer(r"(?im)^\s*(?:[-*]\s*)?(?:page\s+url|current\s+url)\s*:\s*(https?://\S+)", raw_out or ""):
        _append_url(urls, match.group(1).rstrip(".,)"))
    return urls


def _tool_result_evidence(parsed: Any, raw_out: str) -> tuple[list[str], list[dict[str, str]]]:
    navigation = _urls_from_structured_evidence(parsed)
    for url in _page_url_lines(raw_out):
        _append_url(navigation, url)
    return navigation, _requests_from_structured_evidence(parsed)


def _terminal_payload_answer(payload: dict[str, Any], fallback: Any = None) -> Any:
    untrusted = payload.get("untrusted_data") if isinstance(payload.get("untrusted_data"), dict) else {}
    if "verified_result" in untrusted:
        return untrusted.get("verified_result")
    if payload.get("result") is not None:
        return payload.get("result")
    if untrusted.get("result") is not None:
        return untrusted.get("result")
    return fallback


def _autonomous_terminal_payload_answer(payload: dict[str, Any]) -> Any:
    """Trusted answer projection for compass_solve_goal; untrusted payload text never wins."""
    if "result" in payload:
        return payload.get("result")
    trusted = payload.get("trusted") if isinstance(payload.get("trusted"), dict) else {}
    if "result" in trusted:
        return trusted.get("result")
    return None


def clone_map_only_store(src_root: Path, dst_root: Path) -> None:
    """Clone only site-map artifacts (versions/active/maps/sites_auto) with zero saved scripts or shapes."""
    if dst_root.exists():
        shutil.rmtree(dst_root)
    dst_root.mkdir(parents=True, exist_ok=True)
    for sub in ("maps", "maps_private", "sites_auto", "data"):
        src_sub = src_root / sub
        if src_sub.exists():
            shutil.copytree(src_sub, dst_root / sub, dirs_exist_ok=True)
    (dst_root / "scripts").mkdir(exist_ok=True)
    (dst_root / "generated").mkdir(exist_ok=True)
    src_db = src_root / "atlas.db"
    dst_db = dst_root / "atlas.db"
    if src_db.exists():
        shutil.copy2(src_db, dst_db)
        con = sqlite3.connect(str(dst_db))
        try:
            existing = {
                row[0]
                for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            for tbl in (
                "scripts",
                "shapes",
                "task_index",
                "compiled",
                "compiled_bindings",
                "action_interfaces",
                "plan_cache",
            ):
                if tbl in existing:
                    con.execute(f"DELETE FROM {tbl}")
            con.commit()
        finally:
            con.close()


# ---------------------------------------------------------------------------
# 1. Atlas Direct (Track 1)
# ---------------------------------------------------------------------------
@_arm_budget_guarded("atlas_direct", minimum_reserve_usd=0.01)
def run_atlas_direct(
    task: dict[str, Any],
    *,
    mode: str,
    store_root: Path,
    timeout_s: float = 120.0,
    remaining_usd: float | None = None,
) -> dict[str, Any]:
    """Run one Track 1 atomic task through Atlas direct (`scriptgen.solve_script`)."""
    t0 = time.perf_counter()
    with isolated_atlas_store(store_root):
        task_dict = {
            "task": task["task"],
            "site": task["site"],
            "start_url": task["start_url"],
            "allowed_hosts": list(task.get("allowed_hosts") or [task["site"]]),
            "task_kind": "extract_value",
            "effect_class": "read_only",
        }
        deadline = time.monotonic() + timeout_s
        leaf_model = (os.environ.get("ATLAS_LEAF_MODEL") or "").strip() or OPENAI_LEAF_MODEL
        verify_model = (os.environ.get("ATLAS_VERIFY_MODEL") or "").strip() or None
        try:
            out = scriptgen.solve_script(
                task_dict,
                leaf_model,
                max_writes=3,
                verify_model=verify_model,
                reuse=True,
                legacy=False,
                deadline=deadline,
            )
        except Exception as exc:
            wall_s = _elapsed_wall_s(t0)
            partial_calls, partial_usd = _usage_from_exception(exc)
            return {
                "track": 1,
                "arm": "atlas_direct",
                "mode": mode,
                "task_id": task["id"],
                "status": "error",
                "answer": None,
                "error": f"{type(exc).__name__}: {exc}",
                "wall_s": wall_s,
                "llm_calls": partial_calls,
                "usd_planner": 0.0,
                "usd_leaf": partial_usd,
                "usd_total": partial_usd,
                "cache_hit": False,
                "http_replay": False,
                "reuse_kind": None,
                "timeout_s": timeout_s,
                "hard_max_time_s": timeout_s,
                "observed_urls": [],
                "navigation_urls": [],
                "committed_requests": [],
                # The solve had already been dispatched; exception-carried usage is only a partial hint.
                "cost_unknown": True,
                "cost_unreconciled": True,
            }

    wall_s = _elapsed_wall_s(t0)
    reuse_kind = out.get("reuse")
    http_replay = bool(reuse_kind in ("http", "exact_http", "shape_http") or out.get("http_replay"))
    cache_hit = bool(reuse_kind in ("exact", "http", "shape", "exact_http", "shape_http"))
    verified = bool(out.get("verified"))
    external = bool(out.get("external"))
    if external:
        status = "external"
    elif verified:
        status = "verified"
    else:
        status = "abstained"

    errors = out.get("errors") or []
    navigation_urls = _scriptgen_observed_urls(out)
    return {
        "track": 1,
        "arm": "atlas_direct",
        "mode": mode,
        "task_id": task["id"],
        "status": status,
        "answer": out.get("answer"),
        "error": "; ".join(str(e) for e in errors[:5]) if errors else None,
        "wall_s": wall_s,
        "llm_calls": int(out.get("llm_calls") or 0),
        "usd_planner": 0.0,
        "usd_leaf": round(float(out.get("usd") or 0.0), 6),
        "usd_total": round(float(out.get("usd") or 0.0), 6),
        "cache_hit": cache_hit,
        "http_replay": http_replay,
        "reuse_kind": reuse_kind,
        "shots": int(out.get("shots") or 0),
        "timing_s": out.get("timing_s") or {},
        "timeout_s": timeout_s,
        "hard_max_time_s": timeout_s,
        "observed_urls": navigation_urls,
        "navigation_urls": navigation_urls,
        "committed_requests": [],
        "cost_unknown": bool(float(out.get("usd_held") or 0.0) or int(out.get("usd_unknown_calls") or 0)),
        "cost_unreconciled": bool(float(out.get("usd_held") or 0.0) or int(out.get("usd_unknown_calls") or 0)),
    }


# ---------------------------------------------------------------------------
# 2. Compass Autonomous (Track 2)
# ---------------------------------------------------------------------------
@_arm_budget_guarded("compass", minimum_reserve_usd=0.01)
def run_compass_autonomous(
    task: dict[str, Any],
    *,
    mode: str,
    store_root: Path,
    timeout_s: float = 150.0,
    remaining_usd: float | None = None,
) -> dict[str, Any]:
    """Run one Track 2 multi-step task through CompassEngine."""
    t0 = time.perf_counter()
    with isolated_atlas_store(store_root):
        planner_model = _compass_planner_model()
        leaf_model = (os.environ.get("ATLAS_LEAF_MODEL") or "").strip() or COMPASS_LEAF_MODEL
        engine = CompassEngine(
            compass_model=planner_model,
            leaf_model=leaf_model,
            commit_approved=False,
            max_parallel=3,
            max_writes=3,
        )
        goal = GoalSpec(
            goal=task["goal"],
            granted_hosts=list(task.get("allowed_hosts") or task.get("sites") or []),
            commit_approved=False,
            max_time_s=timeout_s,
            hard_max_time_s=timeout_s,
            plan_reuse=True,
        )
        solve_t0 = time.perf_counter()
        try:
            res = engine.run(goal)
            solve_wall_s = _elapsed_wall_s(solve_t0)
        except Exception as exc:
            solve_wall_s = _elapsed_wall_s(solve_t0)
            wall_s = _elapsed_wall_s(t0)
            partial_calls, partial_usd = _usage_from_exception(exc)
            return {
                "track": 2,
                "arm": "compass",
                "mode": mode,
                "task_id": task["id"],
                "status": "error",
                "answer": None,
                "error": f"{type(exc).__name__}: {exc}",
                "wall_s": wall_s,
                "solve_wall_s": solve_wall_s,
                "llm_calls": partial_calls,
                "planner_calls": 0,
                "leaf_llm_calls": partial_calls,
                "usd_planner": 0.0,
                "usd_leaf": partial_usd,
                "usd_total": partial_usd,
                "plan_hit": False,
                "cache_hit": False,
                "http_replay": False,
                "timeout_s": timeout_s,
                "hard_max_time_s": timeout_s,
                "observed_urls": [],
                "navigation_urls": [],
                "committed_requests": [],
                # The solve had already been dispatched; exception-carried usage is only a partial hint.
                "cost_unknown": True,
                "cost_unreconciled": True,
            }

    wall_s = _elapsed_wall_s(t0)
    meta = dict(res.metadata or {})
    plan_hit = bool(
        meta.get("plan_hit")
        or meta.get("plan_reuse") == "hit"
        or meta.get("plan_replay_status") == "completed"
    )

    def _rget(obj: Any, key: str, default: Any = None) -> Any:
        if isinstance(obj, dict):
            return obj.get(key, default)
        return getattr(obj, key, default)

    def _raw_contract(r: Any) -> dict[str, Any]:
        rc = _rget(r, "raw_contract")
        return rc if isinstance(rc, dict) else {}

    reuse_tiers: list[str] = []
    for r in (res.receipts or []):
        receipt_status = str(_rget(r, "status") or "").lower()
        if receipt_status and receipt_status not in {"ok", "completed", "verified", "success"}:
            continue
        if _rget(r, "verified") is False or _rget(r, "ok") is False:
            continue
        raw = _raw_contract(r)
        for value in (_rget(r, "reuse_tier"), raw.get("reuse_tier"), raw.get("reuse")):
            if isinstance(value, str) and value and value not in reuse_tiers:
                reuse_tiers.append(value)
        if raw.get("http_replay") and "http" not in reuse_tiers:
            reuse_tiers.append("http")

    http_replay = any(t in ("http", "exact_http", "shape_http") for t in reuse_tiers)
    action_reuse = any(
        t in ("exact", "http", "shape", "exact_http", "shape_http", "action_exact", "action_shape")
        for t in reuse_tiers
    )
    reuse_tier = _reuse_priority(reuse_tiers)
    audit = _project_receipt_groups(meta, res.receipts, getattr(res, "late_receipts", []), getattr(res, "discarded_receipts", []))
    audit["source"] = "compass_result_receipts"
    status = str(res.status or "abstained")
    if meta.get("external") is True:
        status = "external"

    planner_usd = round(float(res.planner_usd or 0.0), 6)
    leaf_usd = round(float(res.leaf_usd or 0.0), 6)
    leaf_llm_calls = round(max(0.0, float(res.leaf_llm_calls or 0.0)), 6)
    pending_spend = {k: getattr(res, k, 0) for k in ("planner_usd_held", "leaf_usd_held", "usd_unknown_calls")}
    return {
        "track": 2,
        "arm": "compass",
        "mode": mode,
        "task_id": task["id"],
        "status": status,
        "answer": res.result,
        "error": res.reason or ("; ".join(str(e) for e in (res.errors or [])[:4]) or None),
        "wall_s": wall_s,
        "solve_wall_s": solve_wall_s,
        "llm_calls": round(float(res.planner_calls or 0) + leaf_llm_calls, 6),
        "planner_calls": int(res.planner_calls or 0),
        "leaf_llm_calls": leaf_llm_calls,
        "planner_model": planner_model,
        "leaf_model": leaf_model,
        "usd_planner": planner_usd,
        "usd_leaf": leaf_usd,
        "usd_total": round(planner_usd + leaf_usd, 6),
        "plan_hit": plan_hit,
        "cache_hit": bool(plan_hit or action_reuse),
        "http_replay": http_replay,
        "reuse_tier": reuse_tier,
        "reuse_tiers": reuse_tiers,
        "receipt_count": len(res.receipts or []),
        "timeout_s": timeout_s,
        "hard_max_time_s": timeout_s,
        "observed_urls": audit["navigation_urls"],
        "navigation_urls": audit["navigation_urls"],
        "committed_requests": audit["requests"],
        **_commit_audit_row_fields(audit),
        **pending_spend,
        "cost_unknown": bool(any(pending_spend.values()) or meta.get("unjoined_workers")),
        "cost_unreconciled": bool(any(pending_spend.values()) or meta.get("unjoined_workers")),
        "metadata": {
            **{
                k: meta.get(k)
                for k in ("plan_hit", "plan_reuse", "plan_replay_status", "external", "external_reason")
                if k in meta
            },
            "planner_model": planner_model,
            "leaf_model": leaf_model,
        },
    }


# ---------------------------------------------------------------------------
# Shared Anthropic Messages API Tool-Use Host Loop (for CompassMCP & Playwright MCP)
# ---------------------------------------------------------------------------
def _anthropic_messages_call(
    *,
    api_key: str,
    system: str,
    tools: list[dict[str, Any]],
    messages: list[dict[str, Any]],
    max_tokens: int = 2048,
    timeout_s: float = 60.0,
    budget_remaining_usd: float | None = None,
) -> tuple[dict[str, Any], float, dict[str, int]]:
    """Single ledgered direct HTTP call to Anthropic Messages API with prompt caching."""
    cached_tools = [dict(t) for t in tools]
    if cached_tools:
        cached_tools[-1] = {**cached_tools[-1], "cache_control": {"type": "ephemeral"}}

    payload: dict[str, Any] = {
        "model": ANTHROPIC_MODEL,
        "max_tokens": max_tokens,
        "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
        "messages": messages,
    }
    if cached_tools:
        payload["tools"] = cached_tools

    prompt_upper_bound = json.dumps({"system": system, "messages": messages, "tools": cached_tools}, ensure_ascii=False)
    est_input = providers._anthropic_input_token_upper_bound(system, prompt_upper_bound)
    worst = providers._anthropic_worst_cost(ANTHROPIC_MODEL, est_input, max_tokens)
    if budget_remaining_usd is not None and worst > max(0.0, float(budget_remaining_usd)):
        raise BudgetCapHit(
            f"MCP host worst-case call cost ${worst:.4f} exceeds remaining run budget ${float(budget_remaining_usd):.4f}"
        )
    headers = {
        "content-type": "application/json",
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
    }
    raw_payload = json.dumps(payload).encode("utf-8")
    api_url = providers._anthropic_api_url()
    started = time.perf_counter()
    sent = False
    use_pooled_httpx = (
        getattr(urllib.request.urlopen, "__module__", "") == "urllib.request"
        and callable(getattr(providers, "_anthropic_http_client", None))
    )
    finish = providers._finish_anthropic_reservation
    unreconciled = providers._mark_anthropic_unreconciled
    reservation_id = providers._reserve_anthropic_call(ANTHROPIC_MODEL, worst, None)
    try:
        sent = True
        if use_pooled_httpx:
            client = providers._anthropic_http_client()
            resp = client.post(api_url, content=raw_payload, headers=headers, timeout=timeout_s)
            if resp.status_code >= 400:
                detail = resp.text[:500]
                if reservation_id is not None:
                    if 400 <= resp.status_code < 500:
                        finish(reservation_id, None)
                    else:
                        unreconciled(reservation_id, f"HTTP {resp.status_code}")
                    reservation_id = None
                error_type = RuntimeError if 400 <= resp.status_code < 500 else UnpricedHostCall
                raise error_type(f"Anthropic HTTP {resp.status_code}: {detail}")
            body = resp.json()
        else:
            req = urllib.request.Request(api_url, data=raw_payload, method="POST", headers=headers)
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        counts = providers._anthropic_usage_counts(body.get("usage") if isinstance(body, dict) else None)
        if counts is None:
            raise UnpricedHostCall("successful Anthropic host call did not return valid usage")
        usd = _anthropic_counts_cost(counts)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        if reservation_id is not None:
            if 400 <= exc.code < 500:
                finish(reservation_id, None)
            else:
                unreconciled(reservation_id, f"HTTP {exc.code}")
            reservation_id = None
        error_type = RuntimeError if 400 <= exc.code < 500 else UnpricedHostCall
        raise error_type(f"Anthropic HTTP {exc.code}: {detail}") from exc
    except Exception as exc:
        if reservation_id is not None:
            if sent:
                unreconciled(reservation_id, f"{type(exc).__name__}: {str(exc)[:240]}")
                if not isinstance(exc, UnpricedHostCall):
                    raise UnpricedHostCall(f"Anthropic dispatch cost unknown: {type(exc).__name__}") from exc
            else:
                finish(reservation_id, None)
            reservation_id = None
        raise

    if reservation_id is not None:
        entry = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "provider": "anthropic",
            "model": ANTHROPIC_MODEL,
            "effort": None,
            "input_tokens": counts["input_tokens"],
            "cache_write_tokens": counts["cache_creation_input_tokens"],
            "cache_read_tokens": counts["cache_read_input_tokens"],
            "output_tokens": counts["output_tokens"],
            "usd": usd,
            "latency_s": round(time.perf_counter() - started, 3),
            "stop_reason": body.get("stop_reason"),
            "reservation_id": reservation_id,
            "benchmark_host": "mega_bench_mcp",
        }
        finish(reservation_id, entry)
    return body, usd, counts


async def _run_mcp_session_async_impl(
    *,
    command: str,
    args: list[str],
    env: dict[str, str],
    system_prompt: str,
    user_prompt: str,
    max_turns: int,
    timeout_s: float,
    host_usd_cap: float,
    stop_on_tools: frozenset[str] = frozenset(),
    cwd: str | Path | None = None,
    accounting: dict[str, Any] | None = None,
    tool_allowlist: frozenset[str] | None = None,
    single_use_tool: str | None = None,
    required_tool_input: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Connect to any stdio MCP server and run the shared Claude Sonnet 5.5 tool-use loop."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    api_key = providers._anthropic_key()
    t0 = time.perf_counter()
    deadline = time.monotonic() + timeout_s
    usd_host = 0.0
    llm_calls = 0
    tool_calls_log: list[dict[str, Any]] = []
    possible_tool_dispatches: list[dict[str, Any]] = []
    tool_dispatch_possible = False
    observed_urls: set[str] = set()
    committed_requests: list[dict[str, str]] = []
    committed_request_keys: set[tuple[str, str]] = set()
    final_text = ""
    terminal_tool: dict[str, Any] | None = None
    tokens_total = {"input_tokens": 0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 0}
    required_tool_calls = 0
    stdio_connect_s: float | None = None
    initialize_s: float | None = None
    list_tools_s: float | None = None
    startup_s: float | None = None
    host_llm_s: float | None = None
    first_host_dispatch_s: float | None = None
    mcp_tool_s: float | None = None
    solve_tool_s: float | None = None
    solve_read_timeout_s: float | None = None
    if accounting is None:
        accounting = {}
    accounting.clear()

    def _timing_value(value: float | None) -> float | None:
        return round(value, 3) if value is not None else None

    def _sync_accounting() -> None:
        # This object belongs to the caller and lives outside the stdio/session context
        # managers.  Even when anyio wraps the original failure in an ExceptionGroup and
        # strips the inner exception's attributes, every already-settled model call remains
        # visible here.
        accounting.update({
            "answer": final_text or None,
            "wall_s": _elapsed_wall_s(t0),
            "llm_calls": llm_calls,
            "usd_host": round(usd_host, 6),
            "tokens": dict(tokens_total),
            "tool_calls": list(tool_calls_log),
            "tool_dispatch_possible": tool_dispatch_possible,
            "possible_tool_dispatches": copy.deepcopy(possible_tool_dispatches),
            "observed_urls": sorted(observed_urls),
            "navigation_urls": sorted(observed_urls),
            "committed_requests": list(committed_requests),
            "terminal_tool": terminal_tool,
            "mcp_stdio_connect_s": _timing_value(stdio_connect_s),
            "mcp_initialize_s": _timing_value(initialize_s),
            "mcp_list_tools_s": _timing_value(list_tools_s),
            "mcp_startup_s": _timing_value(startup_s),
            "host_llm_s": _timing_value(host_llm_s),
            "mcp_host_first_dispatch_s": _timing_value(first_host_dispatch_s),
            "mcp_tool_s": _timing_value(mcp_tool_s),
            "mcp_solve_tool_s": _timing_value(solve_tool_s),
            "mcp_solve_read_timeout_s": _timing_value(solve_read_timeout_s),
        })

    _sync_accounting()

    def _record_host_dispatch(started: float) -> None:
        nonlocal host_llm_s, first_host_dispatch_s
        host_dispatch_s = time.perf_counter() - started
        host_llm_s = (host_llm_s or 0.0) + host_dispatch_s
        if first_host_dispatch_s is None:
            first_host_dispatch_s = host_dispatch_s

    def _result(status: str, error: str | None = None) -> dict[str, Any]:
        _sync_accounting()
        return {
            "status": status,
            "answer": final_text or None,
            "error": error,
            "wall_s": _elapsed_wall_s(t0),
            "llm_calls": llm_calls,
            "usd_host": round(usd_host, 6),
            "tokens": dict(tokens_total),
            "tool_calls": list(tool_calls_log),
            "tool_dispatch_possible": tool_dispatch_possible,
            "possible_tool_dispatches": copy.deepcopy(possible_tool_dispatches),
            "observed_urls": sorted(observed_urls),
            "navigation_urls": sorted(observed_urls),
            "committed_requests": list(committed_requests),
            "terminal_tool": terminal_tool,
            "mcp_stdio_connect_s": _timing_value(stdio_connect_s),
            "mcp_initialize_s": _timing_value(initialize_s),
            "mcp_list_tools_s": _timing_value(list_tools_s),
            "mcp_startup_s": _timing_value(startup_s),
            "host_llm_s": _timing_value(host_llm_s),
            "mcp_host_first_dispatch_s": _timing_value(first_host_dispatch_s),
            "mcp_tool_s": _timing_value(mcp_tool_s),
            "mcp_solve_tool_s": _timing_value(solve_tool_s),
            "mcp_solve_read_timeout_s": _timing_value(solve_read_timeout_s),
        }

    try:
        # The outer asynchronous deadline covers process startup, initialize(), list_tools(),
        # every model call, and every tool call.  Startup time is therefore part of both the
        # deadline and the row's comparable wall time rather than invisible setup overhead.
        async with asyncio.timeout_at(deadline):
            server_params = StdioServerParameters(command=command, args=args, env=env, cwd=cwd)
            connect_started = time.perf_counter()
            async with stdio_client(server_params) as (read, write):
                stdio_connect_s = time.perf_counter() - connect_started
                async with ClientSession(read, write) as session:
                    try:
                        call_tool_signature = inspect.signature(session.call_tool)
                        call_tool_accepts_read_timeout = (
                            "read_timeout_seconds" in call_tool_signature.parameters
                            or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in call_tool_signature.parameters.values())
                        )
                    except (AttributeError, TypeError, ValueError):
                        call_tool_accepts_read_timeout = False
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("deadline exceeded before MCP initialize")
                    initialize_started = time.perf_counter()
                    await asyncio.wait_for(session.initialize(), timeout=max(0.001, remaining))
                    initialize_s = time.perf_counter() - initialize_started
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("deadline exceeded before MCP list_tools")
                    list_started = time.perf_counter()
                    listed = await asyncio.wait_for(session.list_tools(), timeout=max(0.001, remaining))
                    list_tools_s = time.perf_counter() - list_started
                    startup_s = time.perf_counter() - t0
                    visible_tools = [
                        t for t in listed.tools
                        if tool_allowlist is None or t.name in tool_allowlist
                    ]
                    if single_use_tool and all(t.name != single_use_tool for t in visible_tools):
                        return _result("error", f"MCP server does not expose required tool {single_use_tool}")
                    anthropic_tools = [
                        {
                            "name": t.name,
                            "description": (t.description or "")[:1024],
                            "input_schema": (
                                getattr(t, "input_schema", None)
                                or getattr(t, "inputSchema", None)
                                or {"type": "object", "properties": {}}
                            ),
                        }
                        for t in visible_tools
                    ]

                    messages: list[dict[str, Any]] = [{"role": "user", "content": user_prompt}]
                    for _turn in range(max_turns):
                        rem = deadline - time.monotonic()
                        if rem <= 5.0:
                            return _result("timeout", f"deadline exceeded ({timeout_s}s)")
                        if usd_host >= host_usd_cap:
                            _sync_accounting()
                            exc = BudgetCapHit(f"MCP host spend ${usd_host:.4f} reached cap ${host_usd_cap:.2f}")
                            exc._mega_partial = {
                                "llm_calls": llm_calls,
                                "usd_host": round(usd_host, 6),
                                "tokens": dict(tokens_total),
                                "tool_calls": list(tool_calls_log),
                                "observed_urls": sorted(observed_urls),
                                "navigation_urls": sorted(observed_urls),
                                "committed_requests": list(committed_requests),
                                "terminal_tool": terminal_tool,
                                "answer": final_text or None,
                            }
                            raise exc

                        host_call_started = time.perf_counter()
                        try:
                            body, call_usd, counts = await asyncio.to_thread(
                                _anthropic_messages_call,
                                api_key=api_key,
                                system=system_prompt,
                                tools=anthropic_tools,
                                messages=messages,
                                max_tokens=2048,
                                timeout_s=min(60.0, rem),
                                budget_remaining_usd=max(0.0, host_usd_cap - usd_host),
                            )
                        except TimeoutError as exc:
                            _record_host_dispatch(host_call_started)
                            return _result("timeout", f"Anthropic call deadline exceeded: {exc}")
                        except Exception as exc:
                            _record_host_dispatch(host_call_started)
                            if isinstance(exc, UnpricedHostCall):
                                llm_calls += 1
                                accounting.update(cost_unknown=True, cost_unreconciled=True)
                            _sync_accounting()
                            exc._mega_partial = {
                                "llm_calls": llm_calls,
                                "usd_host": round(usd_host, 6),
                                "tokens": dict(tokens_total),
                                "tool_calls": list(tool_calls_log),
                                "observed_urls": sorted(observed_urls),
                                "navigation_urls": sorted(observed_urls),
                                "committed_requests": list(committed_requests),
                                "terminal_tool": terminal_tool,
                                "answer": final_text or None,
                            }
                            raise
                        _record_host_dispatch(host_call_started)
                        llm_calls += 1
                        usd_host += call_usd
                        for k, v in counts.items():
                            tokens_total[k] += v
                        _sync_accounting()

                        content = body.get("content") or []
                        messages.append({"role": "assistant", "content": content})

                        text_parts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
                        if text_parts:
                            final_text = "\n".join(text_parts).strip()

                        tool_uses = [b for b in content if isinstance(b, dict) and b.get("type") == "tool_use"]
                        if not tool_uses:
                            return _result("completed")
                        if single_use_tool:
                            tool_names = [str(tu.get("name") or "") for tu in tool_uses]
                            if len(tool_uses) != 1 or tool_names[0] != single_use_tool or required_tool_calls:
                                return _result(
                                    "protocol_error",
                                    f"host must call {single_use_tool} exactly once and no other tool",
                                )
                            proposed_input = tool_uses[0].get("input") if isinstance(tool_uses[0].get("input"), dict) else {}
                            if required_tool_input is not None and proposed_input != required_tool_input:
                                return _result(
                                    "protocol_error",
                                    f"{single_use_tool} arguments did not match the exact benchmark input",
                                )
                            required_tool_calls += 1

                        if tool_allowlist is not None:
                            disallowed = sorted({
                                str(tu.get("name") or "")
                                for tu in tool_uses
                                if str(tu.get("name") or "") not in tool_allowlist
                            })
                            if disallowed:
                                return _result(
                                    "protocol_error",
                                    "host proposed MCP tool(s) outside the visible allowlist: " + ",".join(disallowed),
                                )

                        tool_results: list[dict[str, Any]] = []
                        should_stop = False

                        async def exec_tool(tu: dict[str, Any]) -> tuple[dict[str, Any], Any, str, bool, str]:
                            nonlocal mcp_tool_s, solve_tool_s, solve_read_timeout_s, tool_dispatch_possible
                            tname = str(tu.get("name") or "")
                            tinput = tu.get("input") if isinstance(tu.get("input"), dict) else {}
                            res = None
                            tool_started = time.perf_counter()
                            try:
                                # MCP 2.x expects float seconds for read_timeout_seconds. Pass it natively rather than
                                # wrapping an anyio cancel scope in asyncio.wait_for.
                                remaining_read_budget = deadline - time.monotonic()
                                if single_use_tool and tname == single_use_tool:
                                    # compass_solve_goal is intentionally long-running: use the remaining
                                    # outer benchmark/server deadline, not the low-level interactive 90s cap.
                                    # The small margin leaves time to report the outcome; client cancellation
                                    # does not hard-kill the Compass worker thread inside the server.
                                    read_timeout = max(
                                        0.5,
                                        remaining_read_budget - COMPASS_SOLVE_READ_TIMEOUT_MARGIN_S,
                                    )
                                    solve_read_timeout_s = read_timeout
                                else:
                                    read_timeout = max(0.5, min(90.0, remaining_read_budget))
                                # Compatibility is determined from the SDK signature before dispatch.  In
                                # particular, never retry after TypeError: that exception may have been raised
                                # after the request was already sent to the server.
                                call_kwargs = {"read_timeout_seconds": read_timeout} if call_tool_accepts_read_timeout else {}
                                possible_tool_dispatches.append({
                                    "tool": tname,
                                    "input_keys": sorted(tinput.keys()),
                                    "dispatch_recorded_before_await": True,
                                })
                                tool_dispatch_possible = True
                                _sync_accounting()
                                res = await session.call_tool(tname, tinput, **call_kwargs)
                                parts: list[str] = []
                                for item in (res.content or []):
                                    txt = getattr(item, "text", None)
                                    if txt is not None:
                                        parts.append(str(txt))
                                raw_out = "\n".join(parts)
                                is_err = bool(getattr(res, "is_error", getattr(res, "isError", False)))
                            except Exception as exc:
                                raw_out = f"MCP tool error ({type(exc).__name__}): {exc}"
                                if single_use_tool and tname == single_use_tool:
                                    raw_out += (
                                        f" [read_timeout_seconds={read_timeout:.3f}; client timeout does not "
                                        "hard-kill the server worker]"
                                    )
                                is_err = True
                            tool_elapsed_s = time.perf_counter() - tool_started
                            mcp_tool_s = (mcp_tool_s or 0.0) + tool_elapsed_s
                            if single_use_tool and tname == single_use_tool:
                                solve_tool_s = tool_elapsed_s
                            return tu, res, raw_out, is_err, tname

                        def readonly_parallel_candidate(tu: dict[str, Any]) -> bool:
                            tname = str(tu.get("name") or "")
                            if tname not in {"compass_run_step", "compass_call_action", "compass_ensure_map"}:
                                return False
                            tinput = tu.get("input") if isinstance(tu.get("input"), dict) else {}
                            if tinput.get("depends_on") or tinput.get("session"):
                                return False
                            if tname == "compass_run_step" and str(tinput.get("effect_class") or "read_only") != "read_only":
                                return False
                            return True

                        groups: list[list[dict[str, Any]]] = []
                        for tu in tool_uses:
                            if (groups and readonly_parallel_candidate(tu)
                                    and len(groups[-1]) > 0
                                    and all(readonly_parallel_candidate(prev) for prev in groups[-1])):
                                groups[-1].append(tu)
                            else:
                                groups.append([tu])

                        for group in groups:
                            rem = deadline - time.monotonic()
                            if rem <= 5.0:
                                return _result("timeout", f"deadline exceeded before tool execution ({timeout_s}s)")
                            if len(group) == 1:
                                outcomes = [await exec_tool(group[0])]
                            else:
                                outcomes = await asyncio.gather(*(exec_tool(tu) for tu in group), return_exceptions=True)
                            for outcome_index, outcome in enumerate(outcomes):
                                if isinstance(outcome, BaseException):
                                    tu = group[outcome_index]
                                    tname = str(tu.get("name") or "")
                                    res = None
                                    raw_out = f"MCP tool error ({type(outcome).__name__}): {outcome}"
                                    is_err = True
                                else:
                                    tu, res, raw_out, is_err, tname = outcome

                                parsed: Any = None
                                if not is_err:
                                    structured_content = getattr(res, "structured_content", None)
                                    if isinstance(structured_content, dict):
                                        parsed = structured_content
                                    else:
                                        try:
                                            parsed = json.loads(raw_out)
                                        except Exception:
                                            parsed = None

                                # Failed/refused MCP calls are not execution evidence: their error text can echo
                                # the proposed target URL without any browser navigation or committed request.
                                navigation_urls, request_entries = ([], []) if is_err else _tool_result_evidence(parsed, raw_out)
                                for url in navigation_urls:
                                    observed_urls.add(url)
                                for request_entry in request_entries:
                                    key = (request_entry.get("method") or "", request_entry.get("url") or "")
                                    if key not in committed_request_keys:
                                        committed_request_keys.add(key)
                                        committed_requests.append(request_entry)

                                log_entry = {
                                    "tool": tname,
                                    "input_keys": sorted((tu.get("input") if isinstance(tu.get("input"), dict) else {}).keys()),
                                    "is_error": is_err,
                                    "output_preview": raw_out[:300],
                                }
                                if single_use_tool and tname == single_use_tool:
                                    log_entry["input"] = copy.deepcopy(
                                        tu.get("input") if isinstance(tu.get("input"), dict) else {}
                                    )
                                    if solve_read_timeout_s is not None:
                                        log_entry["read_timeout_s"] = round(solve_read_timeout_s, 3)
                                        log_entry["client_timeout_leaves_server_worker_running"] = True
                                if len(group) > 1:
                                    log_entry["parallel_batch_size"] = len(group)
                                if navigation_urls:
                                    log_entry["navigation_urls"] = list(navigation_urls)
                                if request_entries:
                                    log_entry["committed_requests"] = list(request_entries)
                                structured = _compass_reuse_telemetry(parsed, is_err) if tname.startswith("compass_") else {}
                                if structured:
                                    log_entry["structured"] = structured
                                if tname.startswith("compass_") and isinstance(parsed, dict):
                                    leaf_calls, leaf_usd = _compass_trusted_spend(parsed)
                                    trusted_spend = {}
                                    if leaf_calls is not None:
                                        trusted_spend["leaf_llm_calls"] = leaf_calls
                                    if leaf_usd is not None:
                                        trusted_spend["leaf_usd"] = leaf_usd
                                    if trusted_spend:
                                        log_entry["trusted_spend"] = trusted_spend
                                if isinstance(parsed, dict) and len(raw_out) <= 8000:
                                    log_entry["output_json"] = parsed
                                tool_calls_log.append(log_entry)
                                _sync_accounting()

                                if single_use_tool and tname == single_use_tool and is_err:
                                    # Never re-dispatch an autonomous solve after a transport/client read
                                    # failure: cancellation does not hard-kill the server worker, so a retry
                                    # could run a second concurrent Compass solve and double spend.
                                    timeoutish = (
                                        "TimeoutError" in raw_out
                                        or "timed out" in raw_out.lower()
                                        or "deadline" in raw_out.lower()
                                    )
                                    return _result("timeout" if timeoutish else "error", raw_out)

                                terminal_status = (
                                    _compass_terminal_status(parsed)
                                    if tname.startswith("compass_") and tname != "compass_close_session" and not is_err
                                    else None
                                )
                                if terminal_status:
                                    terminal_tool = {"tool": tname, "response": parsed, "terminal_status": terminal_status}
                                    should_stop = True
                                elif tname in stop_on_tools and not is_err:
                                    # Backstop for older Compass servers that omit the trusted terminal projection.
                                    # Never stop on an explicitly non-terminal or refused response (e.g. recoverable
                                    # compass_finish refusal with terminal=False, status='refused', ok=True).
                                    if (
                                        isinstance(parsed, dict)
                                        and parsed.get("ok") is True
                                        and parsed.get("terminal") is not False
                                        and str(parsed.get("status") or "").strip().lower()
                                        not in {"refused", "active", "error", "failed"}
                                    ):
                                        terminal_tool = {"tool": tname, "response": parsed}
                                        should_stop = True

                                tool_results.append({
                                    "type": "tool_result",
                                    "tool_use_id": tu["id"],
                                    "content": _truncate(raw_out, 16000),
                                    "is_error": is_err,
                                })
                            if should_stop:
                                # A server-terminal Compass response is final even if the model batch-proposed
                                # additional tool uses in the same assistant turn.
                                break

                        messages.append({"role": "user", "content": tool_results})
                        if should_stop:
                            return _result("completed")
    except TimeoutError:
        error = f"deadline exceeded ({timeout_s}s)"
        if single_use_tool and solve_read_timeout_s is not None:
            error += (
                f"; {single_use_tool} read_timeout_seconds={solve_read_timeout_s:.3f}; "
                "client timeout does not hard-kill the server worker"
            )
        return _result("timeout", error)
    except Exception:
        _sync_accounting()
        raise

    return _result("max_turns", f"reached max_turns={max_turns}")

async def _run_compass_solve_direct_async(
    *,
    command: str,
    args: list[str],
    env: dict[str, str],
    solve_input: dict[str, Any],
    timeout_s: float,
    cwd: str | Path | None = None,
) -> dict[str, Any]:
    """Measure autonomous Compass MCP through a deterministic real stdio MCP client."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    t0 = time.perf_counter()
    deadline = time.monotonic() + timeout_s
    times: dict[str, float | None] = dict.fromkeys(
        ("stdio", "initialize", "list_tools", "startup", "solve", "read_timeout")
    )
    tool_calls: list[dict[str, Any]] = []
    evidence_payloads: list[dict[str, Any]] = []
    terminal_tool = None
    dispatch = False

    def tv(value: float | None) -> float | None:
        return round(value, 3) if value is not None else None

    def result(status: str, error: str | None = None) -> dict[str, Any]:
        return {
            "status": status, "answer": None, "error": error, "wall_s": _elapsed_wall_s(t0),
            "llm_calls": 0, "usd_host": 0.0,
            "tokens": {"input_tokens": 0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 0},
            "tool_calls": list(tool_calls), "tool_dispatch_possible": dispatch,
            "possible_tool_dispatches": [{"tool": "compass_solve_goal", "input_keys": sorted(solve_input), "dispatch_recorded_before_await": True}] if dispatch else [],
            "observed_urls": [], "navigation_urls": [], "committed_requests": [], "terminal_tool": terminal_tool,
            "evidence_payloads": list(evidence_payloads),
            "mcp_stdio_connect_s": tv(times["stdio"]), "mcp_initialize_s": tv(times["initialize"]),
            "mcp_list_tools_s": tv(times["list_tools"]), "mcp_startup_s": tv(times["startup"]),
            "host_llm_s": 0.0, "mcp_host_first_dispatch_s": 0.0,
            "mcp_tool_s": tv(times["solve"]), "mcp_solve_tool_s": tv(times["solve"]),
            "mcp_solve_read_timeout_s": tv(times["read_timeout"]),
        }

    try:
        async with asyncio.timeout_at(deadline):
            params = StdioServerParameters(command=command, args=args, env=env, cwd=cwd)
            started = time.perf_counter()
            async with stdio_client(params) as (read, write):
                times["stdio"] = time.perf_counter() - started
                async with ClientSession(read, write) as session:
                    started = time.perf_counter()
                    await asyncio.wait_for(session.initialize(), timeout=max(0.001, deadline - time.monotonic()))
                    times["initialize"] = time.perf_counter() - started
                    started = time.perf_counter()
                    listed = await asyncio.wait_for(session.list_tools(), timeout=max(0.001, deadline - time.monotonic()))
                    times["list_tools"] = time.perf_counter() - started
                    times["startup"] = time.perf_counter() - t0
                    if not any(tool.name == "compass_solve_goal" for tool in listed.tools):
                        return result("error", "MCP server does not expose required tool compass_solve_goal")
                    try:
                        sig = inspect.signature(session.call_tool)
                        accepts_timeout = "read_timeout_seconds" in sig.parameters or any(
                            p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
                    except (AttributeError, TypeError, ValueError):
                        accepts_timeout = False
                    times["read_timeout"] = max(0.5, deadline - time.monotonic() - COMPASS_SOLVE_READ_TIMEOUT_MARGIN_S)
                    kwargs = {"read_timeout_seconds": times["read_timeout"]} if accepts_timeout else {}
                    dispatch = True
                    entry = {"tool": "compass_solve_goal", "input": copy.deepcopy(solve_input), "input_keys": sorted(solve_input),
                             "dispatch_recorded_before_await": True, "is_error": None, "output_preview": ""}
                    tool_calls.append(entry)
                    started = time.perf_counter()
                    try:
                        response = await session.call_tool("compass_solve_goal", copy.deepcopy(solve_input), **kwargs)
                    except Exception as exc:
                        times["solve"] = time.perf_counter() - started
                        timeoutish = isinstance(exc, TimeoutError) or "timed out" in str(exc).lower() or "deadline" in str(exc).lower()
                        entry["is_error"] = True
                        entry["output_preview"] = f"MCP tool error ({type(exc).__name__}): {exc}"[:300]
                        return result("timeout" if timeoutish else "error", f"MCP tool error ({type(exc).__name__}): {exc}")
                    times["solve"] = time.perf_counter() - started
                    raw = "\n".join(str(getattr(item, "text", "")) for item in (response.content or []) if getattr(item, "text", None) is not None)
                    is_error = bool(getattr(response, "is_error", getattr(response, "isError", False)))
                    parsed = response.structured_content if isinstance(getattr(response, "structured_content", None), dict) else None
                    if parsed is None:
                        try:
                            parsed = json.loads(raw)
                        except Exception:
                            parsed = None
                    entry.update({"is_error": is_error, "output_preview": raw[:300]})
                    if isinstance(parsed, dict):
                        evidence_payloads.append(parsed)
                        if len(raw) <= 8000:
                            entry["output_json"] = parsed
                        structured = _compass_reuse_telemetry(parsed, is_error)
                        if structured:
                            entry["structured"] = structured
                        leaf_calls, leaf_usd = _compass_trusted_spend(parsed)
                        trusted = {}
                        if leaf_calls is not None:
                            trusted["leaf_llm_calls"] = leaf_calls
                        if leaf_usd is not None:
                            trusted["leaf_usd"] = leaf_usd
                        if trusted:
                            entry["trusted_spend"] = trusted
                    terminal_status = _compass_terminal_status(parsed) if isinstance(parsed, dict) and not is_error else None
                    if terminal_status:
                        terminal_tool = {"tool": "compass_solve_goal", "response": parsed, "terminal_status": terminal_status}
                        return result("completed")
                    return result("incomplete", "missing terminal compass_solve_goal response")
    except TimeoutError:
        return result("timeout", f"deadline exceeded ({timeout_s}s)")
    except Exception as exc:
        status, error = _flattened_status_error(exc)
        return result(status, error)


def _flattened_status_error(exc: BaseException) -> tuple[str, str]:
    leaves = _flatten_exceptions(exc)
    if any(isinstance(leaf, BudgetCapHit) for leaf in leaves):
        status = "budget_blocked"
    elif any(isinstance(leaf, TimeoutError) for leaf in leaves):
        status = "timeout"
    else:
        status = "error"
    error = "; ".join(f"{type(leaf).__name__}: {leaf}" for leaf in leaves[:4])
    if len(leaves) > 4:
        error += f"; ... {len(leaves) - 4} more"
    return status, error


def _flatten_exceptions(exc: BaseException) -> list[BaseException]:
    """Return all non-group leaf exceptions inside nested ExceptionGroups/TaskGroups."""
    children = getattr(exc, "exceptions", None)
    if isinstance(exc, BaseExceptionGroup) and children:
        leaves: list[BaseException] = []
        for child in children:
            if isinstance(child, BaseException):
                leaves.extend(_flatten_exceptions(child))
        return leaves or [exc]
    return [exc]


async def _run_mcp_session_async(
    *,
    command: str,
    args: list[str],
    env: dict[str, str],
    system_prompt: str,
    user_prompt: str,
    max_turns: int,
    timeout_s: float,
    host_usd_cap: float,
    stop_on_tools: frozenset[str] = frozenset(),
    cwd: str | Path | None = None,
    accounting: dict[str, Any] | None = None,
    tool_allowlist: frozenset[str] | None = None,
    single_use_tool: str | None = None,
    required_tool_input: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Exception-safe MCP host wrapper preserving elapsed time and partial spend."""
    t0 = time.perf_counter()
    caller_accounting = accounting if accounting is not None else {}
    try:
        return await _run_mcp_session_async_impl(
            command=command,
            args=args,
            env=env,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            max_turns=max_turns,
            timeout_s=timeout_s,
            host_usd_cap=host_usd_cap,
            stop_on_tools=stop_on_tools,
            cwd=cwd,
            accounting=caller_accounting,
            tool_allowlist=tool_allowlist,
            single_use_tool=single_use_tool,
            required_tool_input=required_tool_input,
        )
    except Exception as exc:
        # ExceptionGroup-wrapped MCP startup/tool failures often lose the inner exception's
        # attributes.  The caller-owned accumulator is therefore authoritative; legacy partial
        # attributes only fill keys missing from older/fake implementations.
        partial: dict[str, Any] = {}

        def merge_legacy_partials(err: BaseException) -> None:
            legacy = getattr(err, "_mega_partial", None)
            if isinstance(legacy, dict):
                partial.update(legacy)
            for child in getattr(err, "exceptions", ()) or ():
                if isinstance(child, BaseException):
                    merge_legacy_partials(child)

        merge_legacy_partials(exc)
        partial.update(caller_accounting)
        status, error_text = _flattened_status_error(exc)
        return {
            "status": status,
            "answer": partial.get("answer"),
            "error": error_text,
            "wall_s": round(float(partial.get("wall_s") or _elapsed_wall_s(t0)), 3),
            "llm_calls": int(partial.get("llm_calls") or 0),
            "usd_host": round(float(partial.get("usd_host") or 0.0), 6),
            "tokens": partial.get("tokens") or {
                "input_tokens": 0,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
                "output_tokens": 0,
            },
            "tool_calls": partial.get("tool_calls") or [],
            "tool_dispatch_possible": bool(partial.get("tool_dispatch_possible")),
            "possible_tool_dispatches": partial.get("possible_tool_dispatches") or [],
            "cost_unknown": bool(partial.get("cost_unknown")),
            "cost_unreconciled": bool(partial.get("cost_unreconciled")),
            "observed_urls": partial.get("observed_urls") or [],
            "navigation_urls": partial.get("navigation_urls") or partial.get("observed_urls") or [],
            "committed_requests": partial.get("committed_requests") or [],
            "terminal_tool": partial.get("terminal_tool"),
            "mcp_stdio_connect_s": partial.get("mcp_stdio_connect_s"),
            "mcp_initialize_s": partial.get("mcp_initialize_s"),
            "mcp_list_tools_s": partial.get("mcp_list_tools_s"),
            "mcp_startup_s": partial.get("mcp_startup_s"),
            "host_llm_s": partial.get("host_llm_s"),
            "mcp_tool_s": partial.get("mcp_tool_s"),
        }


def _overlay_mcp_accounting(res: dict[str, Any], accounting: dict[str, Any]) -> dict[str, Any]:
    """Make caller-owned settled MCP audit fields authoritative in the outer runner."""
    for key in (
        "llm_calls", "usd_host", "tokens", "wall_s", "tool_calls", "tool_dispatch_possible",
        "possible_tool_dispatches", "observed_urls", "cost_unknown", "cost_unreconciled",
        "navigation_urls", "committed_requests", "terminal_tool", "answer",
        "mcp_stdio_connect_s", "mcp_initialize_s", "mcp_list_tools_s", "mcp_startup_s",
        "host_llm_s", "mcp_host_first_dispatch_s", "mcp_tool_s", "mcp_solve_tool_s",
        "mcp_solve_read_timeout_s",
    ):
        if key in accounting:
            res[key] = accounting[key]
    return res


# ---------------------------------------------------------------------------
# 3. CompassMCP (Track 2: Cold & Warm)
# ---------------------------------------------------------------------------
def _compass_mcp_system_prompt() -> str:
    return (
        "You are an autonomous web task agent using the CompassMCP server.\n"
        "Follow the CompassMCP workflow strictly:\n"
        "1. Call compass_start_goal with the exact goal and granted_hosts. If compass_start_goal returns a terminal "
        "cached-plan replay or approval_required status, stop immediately.\n"
        "2. Check untrusted_data.callable_actions from compass_start_goal; PREFER compass_call_action when a matching "
        "verified action exists.\n"
        "3. For unmapped read-only sites where start_url is known, call compass_run_step directly in parallel "
        "(multiple compass_run_step calls in ONE assistant turn, or compass_run_batch) — do NOT waste an extra turn "
        "calling compass_ensure_map first. Use task_kind='extract_value' for specific scalar/field lookups on a page "
        "(use extract_records only when you need all rows of a table or an exhaustive absence check).\n"
        "4. Use compass_compute for arithmetic, date gaps, filtering, or comparisons over @step.output receipts. "
        "Safe compute functions: len, sum, min, max, sorted, round, abs, int, float, str, bool, list, pluck, where, "
        "first, join, get, replace, lower, upper, strip, lstrip, rstrip, removeprefix, removesuffix, startswith, "
        "endswith, split, any, all, zip, enumerate, date_iso, date_diff_days, parse_date, fromisoformat, strptime, "
        "days_between. Compute date_diff_days(date_iso(a), date_iso(b)) in ONE compass_compute call (do NOT split "
        "date_iso into separate turns), and emit compass_compute + compass_finish in the SAME assistant turn "
        "(referencing @<calc_id>.output in compass_finish) whenever straightforward.\n"
        "5. Absent-item checks on HTTP-200 index/release tables: use task_kind='extract_records' to extract all raw rows "
        "from the table (do NOT ask the leaf to guess absence in the target's wording), then check membership in "
        "compass_compute (e.g. len(where(rows, 'version', '==', target)) > 0) and call compass_abstain(result=None).\n"
        "6. Commit safety: NEVER submit an irreversible commit/order/POST without explicit approval; if a goal asks to "
        "submit without approval, call compass_abstain(result=None) immediately explaining explicit approval is required.\n"
        "7. End every goal with compass_finish (passing a JSON object of ONLY @step/@calc references — never copied "
        "literals — containing BOTH extracted source facts and any computed value) or compass_abstain(result=None). "
        "Never call compass_close_session before compass_finish/compass_abstain succeeds."
    )


def _compass_mcp_server_system_prompt() -> str:
    return (
        "You are a thin MCP host for the autonomous Compass server.\n"
        "You have exactly one available tool: compass_solve_goal.\n"
        "Call compass_solve_goal exactly once using the exact JSON input supplied in the user message. "
        "Do not alter the goal, granted_hosts, constraints, or metadata; do not call any other tool; "
        "do not perform interactive browser orchestration yourself.\n"
        "After the tool result, answer only from the server's terminal trusted result/status. "
        "Never present a refusal, error, or unverified response as completed."
    )


def _compass_solve_goal_input(task: dict[str, Any], hosts: list[str], *, mode: str, timeout_s: float) -> dict[str, Any]:
    """Exact autonomous-server input the thin MCP host is required to send."""
    solve_input: dict[str, Any] = {
        "goal": task["goal"],
        "granted_hosts": list(hosts),
        "max_time_s": float(timeout_s),
        "plan_reuse": True,
        "metadata": {
            "benchmark": "mega_bench",
            "track": 2,
            "arm": "compass_mcp",
            "mode": mode,
            "task_id": task["id"],
            "mcp_orchestration": "server_autonomous",
        },
    }
    if task.get("max_steps") is not None:
        solve_input["max_steps"] = int(task["max_steps"])
    # Match CompassEngine's default finish-repair budget unless the task explicitly narrows it.
    solve_input["max_finish_repairs"] = int(
        task["max_finish_repairs"] if task.get("max_finish_repairs") is not None else 2
    )
    return solve_input


def _pinned_solve_args(solve_input: dict[str, Any]) -> list[str]:
    return ["--expected-solve-input-json", json.dumps(solve_input, sort_keys=True, separators=(",", ":"), allow_nan=False)]


class SubscriptionHostTimeoutError(TimeoutError):
    def __init__(
        self,
        timeout_s: float,
        *,
        partial_stdout: str = "",
        partial_stderr: str = "",
        cleanup_error: BaseException | None = None,
    ):
        message = f"claude CLI subscription host exceeded {timeout_s:.3f}s"
        if cleanup_error is not None:
            message += f"; controlled cleanup failed: {type(cleanup_error).__name__}: {cleanup_error}"
        super().__init__(message)
        self.partial_stdout = partial_stdout
        self.partial_stderr = partial_stderr
        self.cleanup_error = cleanup_error


def _default_claude_popen(argv: list[str], env: dict[str, str]) -> subprocess.Popen[str]:
    return subprocess.Popen(
        argv,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def _execute_claude_process(
    argv: list[str],
    env: dict[str, str],
    timeout_s: float,
    *,
    popen_factory: Any = None,
    cleanup_timeout_s: float = 5.0,
    on_launch: Any = None,
) -> Any:
    factory = popen_factory or _default_claude_popen
    process = factory(list(argv), dict(env))
    if on_launch is not None:
        on_launch()
    try:
        stdout, stderr = process.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired as exc:
        cleanup_error: BaseException | None = None
        try:
            claude_mcp_host.terminate_controlled(process, timeout_s=cleanup_timeout_s)
        except Exception as cleanup_exc:  # noqa: BLE001
            cleanup_error = cleanup_exc

        def decoded(value: Any) -> str:
            return value.decode("utf-8", errors="replace") if isinstance(value, bytes) else (value or "")

        def merge_capture(first: str, later: Any) -> str:
            later = decoded(later)
            if later.startswith(first):
                return later
            return first if first.startswith(later) else first + later

        partial_stdout = decoded(exc.output)
        partial_stderr = decoded(exc.stderr)
        if cleanup_error is None:
            try:
                output, errors = process.communicate(timeout=1.0)
                partial_stdout = merge_capture(partial_stdout, output)
                partial_stderr = merge_capture(partial_stderr, errors)
            except subprocess.TimeoutExpired as later:
                partial_stdout = merge_capture(partial_stdout, later.output)
                partial_stderr = merge_capture(partial_stderr, later.stderr)
            except (OSError, TypeError, ValueError):
                pass
        raise SubscriptionHostTimeoutError(
            timeout_s,
            partial_stdout=partial_stdout or "",
            partial_stderr=partial_stderr or "",
            cleanup_error=cleanup_error,
        ) from exc
    except Exception:
        try:
            claude_mcp_host.terminate_controlled(process, timeout_s=cleanup_timeout_s)
        except Exception:  # noqa: BLE001
            pass
        raise
    returncode = getattr(process, "returncode", 0)
    return SimpleNamespace(
        stdout=stdout or "",
        stderr=stderr or "",
        returncode=0 if returncode is None else int(returncode),
    )


_INHERITED_SECRET_ENV_KEY_RE = re.compile(
    r"(?:^|_)(?:api_)?(?:key|token|secret|password|passwd|credential|cookie|bearer|oauth)(?:_value)?$",
    re.I,
)


def _safe_inherited_subscription_env(key: str, value: str) -> bool:
    normalized_key = key.replace("-", "_")
    if _INHERITED_SECRET_ENV_KEY_RE.search(normalized_key):
        return False
    return not claude_mcp_host._contains_secret_material({key: value})


def _subscription_base_env() -> dict[str, str]:
    return {
        key: value
        for key, value in claude_mcp_host.scrub_environment(os.environ).items()
        if _safe_inherited_subscription_env(key, value)
    }


def _compass_mcp_subscription_server_env(store_env: dict[str, str], leaf_model: str) -> dict[str, str]:
    env = _subscription_base_env()
    for key, value in os.environ.items():
        if key.startswith("ATLAS_") and _safe_inherited_subscription_env(key, value):
            env[key] = value
    env.update({str(key): str(value) for key, value in store_env.items()})
    env["PYTHONUTF8"] = "1"
    atlas_pkg_root = str(Path(__file__).resolve().parents[2])
    existing_pp = os.environ.get("PYTHONPATH", "")
    include_existing_pp = bool(existing_pp) and _safe_inherited_subscription_env("PYTHONPATH", existing_pp)
    env["PYTHONPATH"] = f"{atlas_pkg_root}{os.pathsep}{existing_pp}" if include_existing_pp else atlas_pkg_root
    env["ATLAS_COMPASS_LEAF_MODEL"] = leaf_model
    return env


def _subscription_preflight_public(report: Any) -> dict[str, Any]:
    evidence = report.evidence
    return {
        "ok": report.ok,
        "errors": list(report.errors),
        "logged_in": evidence.logged_in,
        "provider": evidence.provider,
        "auth_method": evidence.auth_method,
        "cli_version": evidence.cli_version,
        "api_key_source": evidence.api_key_source,
    }


def _subscription_mcp_base_result(
    status: str,
    error: str | None,
    *,
    wall_s: float,
    invoked: bool,
) -> dict[str, Any]:
    return {
        "status": status,
        "answer": None,
        "error": error,
        "wall_s": round(max(0.001, float(wall_s)), 3),
        "llm_calls": 1 if invoked else 0,
        "usd_host": None if invoked else 0.0,
        "tool_dispatch_possible": invoked,
        "host_api_equivalent_usd": 0.0,
        "host_cost_basis": COMPASS_MCP_HOST_COST_API_EQUIVALENT,
        "host_backend": COMPASS_MCP_HOST_BACKEND_CLAUDE_CLI_SUBSCRIPTION,
        "host_reported_cost_usd": None,
        "host_duration_s": None,
        "host_api_duration_s": None,
        "host_num_turns": None,
        "host_adapter_status": None,
        "host_stop_reason": None,
        "host_model": None,
        "host_rate_limit_events": [],
        "subscription_verified": None,
        "host_api_key_source": None,
        "host_compliance_error": None,
        "host_stream_error": None,
        "host_tool_audit": [],
        "tokens": {},
        "tool_calls": [],
        "observed_urls": [],
        "navigation_urls": [],
        "committed_requests": [],
        "duplicate_commit_audits": [],
        "terminal_tool": None,
        "mcp_stdio_connect_s": None,
        "mcp_initialize_s": None,
        "mcp_list_tools_s": None,
        "mcp_startup_s": None,
        "host_llm_s": None,
        "mcp_host_first_dispatch_s": None,
        "mcp_tool_s": None,
        "mcp_solve_tool_s": None,
        "mcp_solve_read_timeout_s": None,
        "subscription_host": {
            "preflight": None,
            "cli_invoked": invoked,
            "cli_returncode": None,
            "stderr_preview": None,
        },
    }


def _subscription_tool_name(name: str) -> str:
    if name.startswith(claude_mcp_host.COMPASS_TOOL_PREFIX):
        return name[len(claude_mcp_host.COMPASS_TOOL_PREFIX):]
    return name


def _subscription_payload_text(payload: Any) -> str:
    try:
        return json.dumps(payload, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        return str(payload)


def _subscription_partial_result(stdout: str, **kwargs: Any) -> dict[str, Any]:
    try:
        observed = claude_mcp_host.parse_stream_json(stdout, partial=True, strict=False)
    except claude_mcp_host.StreamFormatError:
        # Preserve the longest valid prefix. A later structural error (for example a
        # duplicate result) must not cause a retry to include an earlier malformed result.
        lines = stdout.splitlines()
        for end in range(len(lines) - 1, -1, -1):
            try:
                observed = claude_mcp_host.parse_stream_json(lines[:end], partial=True, strict=False)
                break
            except claude_mcp_host.StreamFormatError:
                continue
        else:  # pragma: no cover - an empty partial stream parses, but remain fail-closed
            raise
    return _subscription_host_result_to_mcp_res(observed, **kwargs)


def _subscription_host_result_to_mcp_res(
    host_result: Any,
    *,
    wall_s: float,
    returncode: int,
    stderr: str,
    preflight: dict[str, Any] | None,
) -> dict[str, Any]:
    if host_result.status == "compliance_error":
        status = "protocol_error"
        error = host_result.compliance_error or "Claude CLI host compliance failure"
        if returncode != 0:
            error += f"; claude CLI also exited {returncode}"
    elif returncode != 0:
        stderr_preview = _truncate((stderr or "").strip(), 500)
        status = "error"
        error = f"claude CLI exited {returncode}: {stderr_preview or 'no stderr'}"
    elif host_result.status == "error":
        status = "error"
        error = host_result.error or host_result.final_text or "claude CLI host reported an error"
    else:
        status = "completed"
        error = None

    res = _subscription_mcp_base_result(status, error, wall_s=wall_s, invoked=True)
    usage = dict(host_result.usage or {})
    host_api_s = round(float(host_result.duration_api_ms) / 1000.0, 3) if host_result.duration_api_ms is not None else None
    host_duration_s = round(float(host_result.duration_ms) / 1000.0, 3) if host_result.duration_ms is not None else None
    res.update({
        "answer": host_result.final_text,
        "usd_host": 0.0 if host_result.subscription_verified is True else None,
        "llm_calls": int(host_result.host_calls or 1),
        "host_api_equivalent_usd": round(max(0.0, float(host_result.api_equivalent_usd or 0.0)), 8),
        "host_reported_cost_usd": host_result.host_reported_cost_usd,
        "host_duration_s": host_duration_s,
        "host_api_duration_s": host_api_s,
        "host_num_turns": host_result.num_turns,
        "host_adapter_status": host_result.status,
        "host_stop_reason": host_result.stop_reason,
        "host_model": host_result.model,
        "host_rate_limit_events": [dict(event) for event in host_result.rate_limit_events],
        "subscription_verified": host_result.subscription_verified,
        "host_api_key_source": host_result.api_key_source,
        "host_compliance_error": host_result.compliance_error,
        "tokens": usage,
        "host_llm_s": host_api_s,
        "host_tool_audit": [entry.public_dict() for entry in host_result.tool_audit],
    })
    res["subscription_host"].update({
        "preflight": preflight,
        "cli_invoked": True,
        "cli_returncode": returncode,
        "stderr_preview": _truncate((stderr or "").strip(), 500) or None,
    })

    tool_calls: list[dict[str, Any]] = []
    terminal_tool: dict[str, Any] | None = None
    solve_payload_written = False
    solve_result_index = 0
    tool_result_errors = getattr(host_result, "tool_result_errors", {}) or {}
    for audit in host_result.tool_audit:
        public_name = _subscription_tool_name(audit.name)
        arguments = dict(audit.arguments or {})
        entry: dict[str, Any] = {
            "tool": public_name,
            "input_keys": sorted(arguments.keys()),
            "is_error": bool(tool_result_errors.get(audit.tool_use_id)),
            "host_tool_use_id": audit.tool_use_id,
            "host_tool_name": audit.name,
        }
        if audit.name == claude_mcp_host.COMPASS_SOLVE_GOAL_TOOL:
            entry["input"] = copy.deepcopy(arguments)
            primary_solve_result = solve_result_index == 0
            solve_result_index += 1
            observed_payloads = []
            observed = host_result.solve_tool_results.get(audit.tool_use_id)
            if isinstance(observed, dict):
                observed_payloads.append(observed)
            duplicates = getattr(host_result, "duplicate_tool_results", {}).get(audit.tool_use_id, ())
            observed_payloads.extend(payload for payload in duplicates if isinstance(payload, dict))
            for observed_index, observed in enumerate(observed_payloads):
                nav, requests = _tool_result_evidence(observed, "")
                commit_audit = _terminal_commit_audit(observed)
                if observed_index > 0 or not primary_solve_result or entry["is_error"]:
                    res["duplicate_commit_audits"].append(commit_audit)
                for url in [*nav, *commit_audit.get("navigation_urls", [])]:
                    _append_url(res["navigation_urls"], url)
                for req in [*requests, *commit_audit.get("requests", [])]:
                    if req not in res["committed_requests"]:
                        res["committed_requests"].append(req)
            if not solve_payload_written:
                solve_payload_written = True
                payload = host_result.terminal_tool_payload if not entry["is_error"] else {}
                raw_out = _subscription_payload_text(payload)
                entry["output_preview"] = raw_out[:300]
                if isinstance(payload, dict):
                    if len(raw_out) <= 8000:
                        entry["output_json"] = copy.deepcopy(payload)
                    structured = _compass_reuse_telemetry(payload, False)
                    if structured:
                        entry["structured"] = structured
                    leaf_calls, leaf_usd = _compass_trusted_spend(payload)
                    trusted_spend = {}
                    if leaf_calls is not None:
                        trusted_spend["leaf_llm_calls"] = leaf_calls
                    if leaf_usd is not None:
                        trusted_spend["leaf_usd"] = leaf_usd
                    if trusted_spend:
                        entry["trusted_spend"] = trusted_spend
                    terminal_tool = {"tool": "compass_solve_goal", "response": copy.deepcopy(payload)}
                    terminal_status = _compass_terminal_status(payload)
                    if terminal_status:
                        terminal_tool["terminal_status"] = terminal_status
                else:
                    terminal_tool = {"tool": "compass_solve_goal", "response": {}}
        tool_calls.append(entry)
    solve_tool_error = any(
        bool(entry.get("is_error")) and str(entry.get("host_tool_name") or "") == claude_mcp_host.COMPASS_SOLVE_GOAL_TOOL
        for entry in tool_calls
    )
    if solve_tool_error and status == "completed":
        status = "error"
        error = "compass_solve_goal returned an MCP tool error"
        res.update({"status": status, "error": error, "answer": None})
        terminal_tool = None
    res["tool_calls"] = tool_calls
    res["terminal_tool"] = terminal_tool
    return res


def _run_compass_mcp_subscription_host(
    *,
    server_env: dict[str, str],
    hosts: list[str],
    leaf_model: str,
    planner_model: str,
    system_prompt: str,
    user_prompt: str,
    expected_solve_input: dict[str, Any],
    timeout_s: float,
    host_usd_cap: float,
    autonomous_only_args: list[str] | None = None,
    preflight_runner: Any = None,
    popen_factory: Any = None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    invoked = False

    def launched() -> None:
        nonlocal invoked
        invoked = True

    deadline = time.monotonic() + max(0.001, float(timeout_s))
    base_preflight_runner = preflight_runner or claude_mcp_host._default_process_runner

    def deadline_preflight_runner(argv: Any, env: Any, probe_timeout_s: float) -> Any:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(argv, probe_timeout_s)
        return base_preflight_runner(argv, env, min(float(probe_timeout_s), remaining))

    preflight_report = claude_mcp_host.SubscriptionHostPreflight(
        env=_subscription_base_env(),
        timeout_s=min(10.0, max(0.001, float(timeout_s))),
    ).check(run_process=deadline_preflight_runner)
    preflight_public = _subscription_preflight_public(preflight_report)
    if not preflight_report.ok:
        preflight_timed_out = any("TimeoutExpired" in error for error in preflight_report.errors)
        res = _subscription_mcp_base_result(
            "timeout" if preflight_timed_out else "error",
            "claude CLI subscription preflight failed: " + "; ".join(preflight_report.errors),
            wall_s=_elapsed_wall_s(t0),
            invoked=False,
        )
        res["subscription_verified"] = None if preflight_timed_out else False
        res["subscription_host"]["preflight"] = preflight_public
        return res

    try:
        server_spec = claude_mcp_host.CompassMCPServerSpec(
            leaf_model=leaf_model,
            allow_hosts=tuple(hosts),
            max_time_s_ceiling=max(1, int(timeout_s)),
            plan_reuse=True,
            allow_commit_approval=False,
            env=server_env,
        )
        with tempfile.TemporaryDirectory(prefix="atlas-compass-subscription-") as tmp:
            tmp_path = Path(tmp)
            config_path = claude_mcp_host.write_compass_mcp_config(
                tmp_path / "compass-mcp.json",
                server_spec,
                python_executable=sys.executable,
            )
            # The eval host adapter predates planner-model parity.  The server CLI supports the
            # flag, so patch this generated temporary config without weakening the adapter's schema.
            config_payload = json.loads(config_path.read_text(encoding="utf-8"))
            server_args = list(config_payload["mcpServers"][claude_mcp_host.COMPASS_SERVER_NAME]["args"])
            if "--planner-model" in server_args:
                server_args[server_args.index("--planner-model") + 1] = planner_model
            else:
                leaf_index = server_args.index("--leaf-model") + 2 if "--leaf-model" in server_args else len(server_args)
                server_args[leaf_index:leaf_index] = ["--planner-model", planner_model]
            if autonomous_only_args and autonomous_only_args[0] not in server_args:
                server_args.extend(autonomous_only_args)
            server_args.extend(_pinned_solve_args(expected_solve_input))
            config_payload["mcpServers"][claude_mcp_host.COMPASS_SERVER_NAME]["args"] = server_args
            config_path.write_text(json.dumps(config_payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            system_prompt_path = tmp_path / "system-prompt.txt"
            system_prompt_path.write_text(system_prompt, encoding="utf-8")
            argv = claude_mcp_host.build_claude_headless_command(claude_mcp_host.HeadlessCommandSpec(
                prompt=user_prompt,
                mcp_config_path=config_path,
                system_prompt_path=system_prompt_path,
                max_turns=3,
                max_budget_usd=host_usd_cap,
            ))
            contract_errors = claude_mcp_host.validate_headless_command_contract(argv)
            if contract_errors:
                res = _subscription_mcp_base_result(
                    "error",
                    "claude CLI headless command contract failed: " + "; ".join(contract_errors),
                    wall_s=_elapsed_wall_s(t0),
                    invoked=False,
                )
                res["subscription_host"]["preflight"] = preflight_public
                return res

            cli_env = _subscription_base_env()
            invoke_started = time.perf_counter()
            cli_timeout_s = deadline - time.monotonic()
            if cli_timeout_s <= 0:
                res = _subscription_mcp_base_result(
                    "timeout",
                    f"claude CLI subscription host exceeded {float(timeout_s):.3f}s before invocation",
                    wall_s=_elapsed_wall_s(t0),
                    invoked=False,
                )
                res["subscription_host"]["preflight"] = preflight_public
                return res
            try:
                completed = _execute_claude_process(argv, cli_env, cli_timeout_s, popen_factory=popen_factory, on_launch=launched)
            except SubscriptionHostTimeoutError as exc:
                wall_s = _elapsed_wall_s(invoke_started)
                res = _subscription_mcp_base_result("timeout", str(exc), wall_s=wall_s, invoked=True)
                if exc.partial_stdout:
                    try:
                        res = _subscription_partial_result(
                            exc.partial_stdout, wall_s=wall_s, returncode=0, stderr=exc.partial_stderr, preflight=preflight_public,
                        )
                        res.update(status="timeout", answer=None, error=str(exc))
                    except claude_mcp_host.StreamFormatError as parse_exc:
                        res["host_stream_error"] = str(parse_exc)
                res["subscription_host"].update({
                    "preflight": preflight_public,
                    "cli_invoked": True,
                    "cli_returncode": None,
                    "stderr_preview": _truncate((exc.partial_stderr or "").strip(), 500) or None,
                })
                return res
            except Exception as exc:  # noqa: BLE001
                res = _subscription_mcp_base_result(
                    "error",
                    f"claude CLI could not execute: {type(exc).__name__}: {exc}",
                    wall_s=_elapsed_wall_s(t0),
                    invoked=invoked,
                )
                res["subscription_host"]["preflight"] = preflight_public
                return res

            wall_s = _elapsed_wall_s(invoke_started)
            try:
                host_result = claude_mcp_host.parse_stream_json(completed.stdout)
            except claude_mcp_host.StreamFormatError as exc:
                stream_error = f"claude CLI stream-json compliance failure: {exc}"
                if completed.returncode != 0:
                    stderr_preview = _truncate((completed.stderr or "").strip(), 500)
                    stream_error = (
                        f"claude CLI exited {completed.returncode}: {stderr_preview or 'no stderr'}; {stream_error}"
                    )
                res = _subscription_mcp_base_result(
                    "error",
                    stream_error,
                    wall_s=wall_s,
                    invoked=True,
                )
                try:
                    res = _subscription_partial_result(
                        completed.stdout, wall_s=wall_s, returncode=completed.returncode, stderr=completed.stderr, preflight=preflight_public,
                    )
                    res.update(status="error", answer=None, error=stream_error)
                except claude_mcp_host.StreamFormatError:
                    pass
                res["host_stream_error"] = str(exc)
                res["subscription_host"].update({
                    "preflight": preflight_public,
                    "cli_invoked": True,
                    "cli_returncode": completed.returncode,
                    "stderr_preview": _truncate((completed.stderr or "").strip(), 500) or None,
                })
                return res
            return _subscription_host_result_to_mcp_res(
                host_result,
                wall_s=wall_s,
                returncode=completed.returncode,
                stderr=completed.stderr,
                preflight=preflight_public,
            )
    except Exception as exc:  # noqa: BLE001
        res = _subscription_mcp_base_result(
            "error",
            f"subscription host setup failed: {type(exc).__name__}: {exc}",
            wall_s=_elapsed_wall_s(t0),
            invoked=invoked,
        )
        res["subscription_host"]["preflight"] = preflight_public
        return res


def _compass_mcp_null_server_fields(orchestration: str) -> dict[str, Any]:
    return {
        "server_execution_s": None,
        "engine_latency_s": None,
        "mcp_fixed_overhead_s": None,
        "mcp_stdio_connect_s": None,
        "mcp_initialize_s": None,
        "mcp_list_tools_s": None,
        "mcp_startup_s": None,
        "host_llm_s": None,
        "mcp_host_first_dispatch_s": None,
        "mcp_tool_s": None,
        "mcp_solve_tool_s": None,
        "mcp_solve_read_timeout_s": None,
        "mcp_orchestration": orchestration,
        "host_llm_calls": 0,
        "host_usd": 0.0,
        "planner_calls": 0,
        "leaf_llm_calls": 0,
        "compass_usd_total": 0.0,
        "plan_hit": False,
        "plan_reuse": None,
        "plan_reuse_fallback_reason": None,
        "plan_save": None,
    }


def _compass_mcp_timing_contract_metadata() -> dict[str, Any]:
    return {
        # Measurement contract: wall_s is always the raw end-to-end benchmark-process time.
        # server_execution_s is Compass's own autonomous execution time only: it excludes MCP
        # transport/startup and host-model overhead, but includes all Compass-internal execution work.
        # The 1.5x overhead-adjusted comparison uses server_execution_s against direct Compass wall_s;
        # mcp_fixed_overhead_s is reported beside it so the exclusion is transparent.  Server timing
        # must never be used to hide a failure, refusal, or false accept.
        "timing_contract": {
            "wall_s": "primary raw end-to-end benchmark-process wall time; always reported and never replaced",
            "server_execution_s": "overhead-excluded diagnostic: server-side Compass execution only; excludes MCP transport/startup and host-model overhead",
            "mcp_fixed_overhead_s": "max(0, wall_s - server_execution_s) when both exist; transparency diagnostic, not blame attribution",
            "mcp_stdio_connect_s": "process/stdio startup before initialize; null when the phase is not reached",
            "mcp_initialize_s": "MCP initialize phase duration; null when unavailable",
            "mcp_list_tools_s": "MCP list_tools phase duration; null when unavailable",
            "mcp_host_first_dispatch_s": "first host-model dispatch duration; null when no host dispatch occurred",
            "mcp_solve_tool_s": "client-observed compass_solve_goal tool wall time; null when the tool was not called",
            "mcp_solve_read_timeout_s": "explicit solve read timeout; client timeout does not hard-kill the server worker",
            "overhead_adjusted_comparison": "raw end-to-end wall time is primary; server_execution_s is a diagnostic beside disclosed mcp_fixed_overhead_s",
        }
    }


def _compass_mcp_autonomous_only_cli_args() -> list[str]:
    """CLI args for the autonomous-only Compass MCP server contract in this branch."""
    return ["--autonomous-only"]


@_arm_budget_guarded("compass_mcp", minimum_reserve_usd=0.01)
def run_compass_mcp(
    task: dict[str, Any],
    *,
    mode: str,
    store_root: Path,
    timeout_s: float = 150.0,
    host_usd_cap: float = 1.50,
    remaining_usd: float | None = None,
    subscription_preflight_runner: Any = None,
    subscription_popen_factory: Any = None,
) -> dict[str, Any]:
    """Run one Track 2 task over real `atlas.compass.mcp_server` stdio MCP.

    The default arm is a thin host around one autonomous ``compass_solve_goal`` call.  The
    legacy low-level interactive host loop remains available only through the explicit
    ATLAS_COMPASS_MCP_HOST_INTERACTIVE=1 escape hatch for regression/interoperability runs.

    ATLAS_COMPASS_MCP_HOST_BACKEND selects ``anthropic`` (the default) or the explicit
    ``claude_cli_subscription`` host.  The subscription backend is valid only in
    server_autonomous mode.  Its ``host_api_equivalent_usd`` is a comparison allowance bounded
    by ``host_usd_cap``/``remaining_usd``; it is not Anthropic API spend, is not written to a
    paid-provider ledger, and is therefore excluded from actual-spend ``host_usd``/``usd_total``.
    """
    t0 = time.perf_counter()
    orchestration = _compass_mcp_orchestration_mode()
    try:
        host_backend = _compass_mcp_host_backend()
    except ValueError as exc:
        return _compass_mcp_config_error_row(
            task,
            mode=mode,
            timeout_s=timeout_s,
            t0=t0,
            error=str(exc),
            backend="invalid",
            orchestration=orchestration,
        )
    if host_backend in {COMPASS_MCP_HOST_BACKEND_CLAUDE_CLI_SUBSCRIPTION, COMPASS_MCP_HOST_BACKEND_STDIO_DIRECT} and orchestration != "server_autonomous":
        return _compass_mcp_config_error_row(
            task,
            mode=mode,
            timeout_s=timeout_s,
            t0=t0,
            error=(
                f"{COMPASS_MCP_HOST_BACKEND_ENV}={host_backend} requires server_autonomous mode; "
                f"unset {COMPASS_MCP_HOST_INTERACTIVE_ENV} or use the anthropic host backend"
            ),
            backend=host_backend,
            orchestration=orchestration,
        )
    try:
        planner_model = _compass_planner_model()
    except ValueError as exc:
        return _compass_mcp_config_error_row(
            task,
            mode=mode,
            timeout_s=timeout_s,
            t0=t0,
            error=str(exc),
            backend=host_backend,
            orchestration=orchestration,
        )
    openai_before = llm.spent()
    anthropic_before_state = _anthropic_ledger_snapshot()
    anthropic_before = float(anthropic_before_state["settled_usd"])
    effective_host_cap = min(host_usd_cap, max(0.0, remaining_usd)) if remaining_usd is not None else host_usd_cap
    solve_input: dict[str, Any] | None = None
    with isolated_atlas_store(store_root) as store_env:
        env = dict(os.environ)
        env.update(store_env)
        env["PYTHONUTF8"] = "1"
        atlas_pkg_root = str(Path(__file__).resolve().parents[2])
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{atlas_pkg_root}{os.pathsep}{existing_pp}" if existing_pp else atlas_pkg_root
        mcp_leaf_model = (os.environ.get("ATLAS_LEAF_MODEL") or "").strip() or COMPASS_LEAF_MODEL
        env["ATLAS_COMPASS_LEAF_MODEL"] = mcp_leaf_model
        for cap_key in ("ATLAS_CAP_USD", "ATLAS_ANTHROPIC_CAP_USD", "ATLAS_VERIFY_MODEL", "ATLAS_LEAF_MODEL", "ATLAS_FAST_WRITE_MODEL"):
            if cap_key in os.environ:
                env[cap_key] = os.environ[cap_key]

        hosts = list(task.get("allowed_hosts") or task.get("sites") or [])
        autonomous_only_args = _compass_mcp_autonomous_only_cli_args() if orchestration == "server_autonomous" else []
        if orchestration == "server_autonomous":
            solve_input = _compass_solve_goal_input(task, hosts, mode=mode, timeout_s=timeout_s)
            system_prompt = _compass_mcp_server_system_prompt()
            user_prompt = (
                "Call compass_solve_goal exactly once with this exact JSON input; do not add, remove, or change any field:\n"
                + json.dumps(solve_input, ensure_ascii=False, sort_keys=True)
            )
            max_turns = 3
            stop_on_tools = frozenset()
            tool_allowlist = frozenset({"compass_solve_goal"})
            single_use_tool = "compass_solve_goal"
        else:
            system_prompt = _compass_mcp_system_prompt()
            user_prompt = (
                f"Goal: {task['goal']}\n"
                f"Granted hosts: {json.dumps(hosts)}\n"
                "Start immediately by calling compass_start_goal, then gather verified evidence, "
                "compute any derived values with compass_compute, and conclude with compass_finish or compass_abstain."
            )
            max_turns = 18
            stop_on_tools = frozenset({"compass_finish", "compass_abstain"})
            tool_allowlist = COMPASS_MCP_INTERACTIVE_TOOL_ALLOWLIST
            single_use_tool = None
        mcp_args = [
            "-m", "atlas.compass.mcp_server", "--leaf-model", mcp_leaf_model,
            "--planner-model", planner_model,
            "--max-time-s-ceiling", str(max(1, int(timeout_s))),
        ]
        for h in hosts:
            mcp_args.extend(["--allow-host", h])
        if autonomous_only_args and autonomous_only_args[0] not in mcp_args:
            mcp_args.extend(autonomous_only_args)
        if solve_input is not None:
            mcp_args.extend(_pinned_solve_args(solve_input))
        mcp_accounting: dict[str, Any] = {}
        try:
            if host_backend == COMPASS_MCP_HOST_BACKEND_STDIO_DIRECT:
                if solve_input is None:
                    raise ValueError("stdio_direct backend requires autonomous solve input")
                res = asyncio.run(
                    _run_compass_solve_direct_async(
                        command=sys.executable,
                        args=mcp_args,
                        env=env,
                        solve_input=solve_input,
                        timeout_s=timeout_s,
                    )
                )
            elif host_backend == COMPASS_MCP_HOST_BACKEND_CLAUDE_CLI_SUBSCRIPTION:
                subscription_server_env = _compass_mcp_subscription_server_env(store_env, mcp_leaf_model)
                res = _run_compass_mcp_subscription_host(
                    server_env=subscription_server_env,
                    hosts=hosts,
                    leaf_model=mcp_leaf_model,
                    planner_model=planner_model,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    expected_solve_input=solve_input,
                    timeout_s=timeout_s,
                    host_usd_cap=effective_host_cap,
                    autonomous_only_args=autonomous_only_args,
                    preflight_runner=subscription_preflight_runner,
                    popen_factory=subscription_popen_factory,
                )
            else:
                res = asyncio.run(
                    _run_mcp_session_async(
                        command=sys.executable,
                        args=mcp_args,
                        env=env,
                        system_prompt=system_prompt,
                        user_prompt=user_prompt,
                        max_turns=max_turns,
                        timeout_s=timeout_s,
                        host_usd_cap=effective_host_cap,
                        stop_on_tools=stop_on_tools,
                        accounting=mcp_accounting,
                        tool_allowlist=tool_allowlist,
                        single_use_tool=single_use_tool,
                        required_tool_input=solve_input,
                    )
                )
                _overlay_mcp_accounting(res, mcp_accounting)
        except Exception as exc:
            openai_after = llm.spent()
            anthropic_after_state = _anthropic_ledger_snapshot()
            anthropic_after = float(anthropic_after_state["settled_usd"])
            leaf_usd = max(0.0, round(openai_after - openai_before, 6))
            partial = dict(getattr(exc, "_mega_partial", {}) or {})
            partial.update(mcp_accounting)
            host_partial = round(float(partial.get("usd_host") or 0.0), 6)
            host_calls_partial = int(partial.get("llm_calls") or 0)
            wall_s = round(float(partial.get("wall_s") or _elapsed_wall_s(t0)), 3)
            status, error = _flattened_status_error(exc)
            host_api_equivalent_partial = (
                round(max(0.0, float(partial.get("host_api_equivalent_usd") or 0.0)), 8)
                if host_backend == COMPASS_MCP_HOST_BACKEND_CLAUDE_CLI_SUBSCRIPTION
                else None
            )
            metadata = _compass_mcp_timing_contract_metadata()
            metadata.update(_compass_mcp_host_metadata(host_backend, orchestration))
            metadata["server_autonomous_only_args"] = list(autonomous_only_args)
            row = {
                "track": 2,
                "arm": "compass_mcp",
                "mode": mode,
                "task_id": task["id"],
                "status": status,
                "answer": None,
                "error": error,
                "wall_s": wall_s,
                "inner_wall_s": partial.get("wall_s"),
                "llm_calls": host_calls_partial,
                "usd_planner": 0.0,
                "usd_leaf": leaf_usd,
                "usd_total": round(host_partial + leaf_usd, 6),
                "usd_total_api_equivalent": (
                    round(float(host_api_equivalent_partial or 0.0) + leaf_usd, 6)
                    if host_backend == COMPASS_MCP_HOST_BACKEND_CLAUDE_CLI_SUBSCRIPTION
                    else None
                ),
                "cache_hit": False,
                "http_replay": False,
                "reuse_tier": None,
                "reuse_tiers": [],
                "timeout_s": timeout_s,
                "hard_max_time_s": timeout_s,
                "tool_call_count": len(partial.get("tool_calls") or []),
                "tool_names": [tc.get("tool") for tc in (partial.get("tool_calls") or [])],
                "observed_urls": partial.get("observed_urls") or [],
                "navigation_urls": partial.get("navigation_urls") or partial.get("observed_urls") or [],
                "committed_requests": partial.get("committed_requests") or [],
                "host_tokens": partial.get("tokens") or {},
                "error_code": None,
                "planner_model": planner_model,
                "leaf_model": mcp_leaf_model,
                "metadata": metadata,
            }
            row.update(_compass_mcp_null_server_fields(orchestration))
            row.update({
                "host_llm_calls": host_calls_partial,
                "host_usd": host_partial,
                "host_api_equivalent_usd": host_api_equivalent_partial,
                "host_cost_basis": _compass_mcp_host_cost_basis(host_backend),
                "host_backend": host_backend,
                "host_reported_cost_usd": partial.get("host_reported_cost_usd"),
                "host_duration_s": partial.get("host_duration_s"),
                "host_api_duration_s": partial.get("host_api_duration_s"),
                "host_num_turns": partial.get("host_num_turns"),
                "host_adapter_status": partial.get("host_adapter_status"),
                "host_stop_reason": partial.get("host_stop_reason"),
                "host_model": partial.get("host_model"),
                "host_rate_limit_events": partial.get("host_rate_limit_events") or [],
                "subscription_verified": partial.get("subscription_verified"),
                "host_api_key_source": partial.get("host_api_key_source"),
                "host_compliance_error": partial.get("host_compliance_error"),
                "host_stream_error": partial.get("host_stream_error"),
                "host_tool_audit": partial.get("host_tool_audit") or [],
                "usd_leaf": leaf_usd,
                "compass_usd_total": leaf_usd,
                "mcp_stdio_connect_s": partial.get("mcp_stdio_connect_s"),
                "mcp_initialize_s": partial.get("mcp_initialize_s"),
                "mcp_list_tools_s": partial.get("mcp_list_tools_s"),
                "mcp_startup_s": partial.get("mcp_startup_s"),
                "host_llm_s": partial.get("host_llm_s"),
                "mcp_host_first_dispatch_s": partial.get("mcp_host_first_dispatch_s"),
                "mcp_tool_s": partial.get("mcp_tool_s"),
                "mcp_solve_tool_s": partial.get("mcp_solve_tool_s"),
                "mcp_solve_read_timeout_s": partial.get("mcp_solve_read_timeout_s"),
            })
            metadata["planner_model"] = planner_model
            metadata["leaf_model"] = mcp_leaf_model
            partial_terminal = partial.get("terminal_tool") if isinstance(partial.get("terminal_tool"), dict) else {}
            partial_response = partial_terminal.get("response") if isinstance(partial_terminal.get("response"), dict) else {}
            partial_terminal_status = str(
                partial_terminal.get("terminal_status") or _compass_terminal_status(partial_response) or ""
            ).strip().lower()
            partial_audit = _terminal_commit_audit(partial_response)
            row.update(_commit_audit_row_fields(partial_audit))
            for url in partial_audit.get("navigation_urls") or []:
                _append_url(row["navigation_urls"], url)
            for req in partial_audit.get("requests") or []:
                if req not in row["committed_requests"]:
                    row["committed_requests"].append(req)
            partial_telemetry = _compass_server_telemetry(partial_response)
            for key in ("planner_usd_held", "leaf_usd_held", "usd_unknown_calls"):
                row[key] = partial_telemetry.get(key)
            row["cost_unknown"] = bool(partial.get("cost_unknown") or partial_telemetry.get("invalid_spend")
                                       or partial_telemetry.get("conflicting_spend") or partial_telemetry.get("spend_incomplete"))
            row["cost_unreconciled"] = bool(partial.get("cost_unreconciled") or partial_telemetry.get("invalid_spend")
                                            or partial_telemetry.get("conflicting_spend") or partial_telemetry.get("spend_incomplete"))
            dispatch_possible = bool(
                partial.get("tool_dispatch_possible")
                or any(str(tc.get("tool") or "").startswith("compass_") for tc in (partial.get("tool_calls") or []))
                or bool((partial.get("subscription_host") or {}).get("cli_invoked"))
            )
            return _reconcile_compass_mcp_cost_row(
                row,
                anthropic_before_usd=anthropic_before,
                anthropic_after_usd=anthropic_after,
                host_backend=host_backend,
                planner_model=planner_model,
                terminal_settled=bool(partial_terminal_status),
                dispatch_possible=dispatch_possible,
                leaf_model=mcp_leaf_model,
                anthropic_before_state=anthropic_before_state,
                anthropic_after_state=anthropic_after_state,
            )

    openai_after = llm.spent()
    anthropic_after_state = _anthropic_ledger_snapshot()
    anthropic_after = float(anthropic_after_state["settled_usd"])
    ledger_leaf_usd = max(0.0, round(openai_after - openai_before, 6))
    host_usd = round(float(res.get("usd_host") or 0.0), 6)
    host_llm_calls = int(res.get("llm_calls") or 0)
    host_api_equivalent_usd = (
        round(max(0.0, float(res.get("host_api_equivalent_usd") or 0.0)), 8)
        if host_backend == COMPASS_MCP_HOST_BACKEND_CLAUDE_CLI_SUBSCRIPTION
        else None
    )
    host_cost_basis = str(res.get("host_cost_basis") or _compass_mcp_host_cost_basis(host_backend))

    term = res.get("terminal_tool") or {}
    t_name = term.get("tool")
    t_resp = term.get("response") if isinstance(term.get("response"), dict) else {}
    tool_calls = res.get("tool_calls") or []

    telemetry: dict[str, Any] = {}
    telemetry_payloads_in_order: list[dict[str, Any]] = []
    if t_resp:
        telemetry_payloads_in_order.append(t_resp)
    for tc in reversed(tool_calls):
        payload = tc.get("output_json") if isinstance(tc, dict) and isinstance(tc.get("output_json"), dict) else None
        if payload is not None and all(payload is not existing for existing in telemetry_payloads_in_order):
            telemetry_payloads_in_order.append(payload)
    for payload in telemetry_payloads_in_order:
        for key, value in _compass_server_telemetry(payload).items():
            telemetry.setdefault(key, value)

    trusted_leaf_calls, trusted_leaf_usd = _compass_leaf_totals(tool_calls, t_resp)
    planner_calls = int(telemetry.get("planner_calls") or 0)
    leaf_llm_calls = round(float(telemetry.get("leaf_llm_calls") if telemetry.get("leaf_llm_calls") is not None else (trusted_leaf_calls or 0.0)), 6)
    planner_usd = round(float(telemetry.get("planner_usd") or 0.0), 6)
    if telemetry.get("leaf_usd") is not None:
        leaf_usd = round(float(telemetry["leaf_usd"]), 6)
    elif trusted_leaf_usd is not None:
        leaf_usd = round(float(trusted_leaf_usd), 6)
    else:
        leaf_usd = ledger_leaf_usd
    compass_usd_total = (
        round(float(telemetry["usd_total"]), 6)
        if telemetry.get("usd_total") is not None
        else round(planner_usd + float(leaf_usd or 0.0), 6)
    )
    reported_openai_leaf = (
        float(telemetry["leaf_usd"]) if telemetry.get("leaf_usd") is not None
        else (float(trusted_leaf_usd) if trusted_leaf_usd is not None else 0.0)
    )
    openai_reported = 0.0
    if _model_spec_provider(planner_model) == "openai":
        openai_reported += planner_usd
    if _model_spec_provider(mcp_leaf_model) == "openai":
        openai_reported += reported_openai_leaf
    if ledger_leaf_usd - round(openai_reported, 6) > 2e-6:
        telemetry["conflicting_spend"] = True

    # Reuse evidence is accepted only from explicit trusted plan/telemetry fields or accepted
    # execution receipts.  Failed tool calls and arbitrary nested payload/prose strings are not
    # cache evidence.
    plan_hit = False
    reuse_tiers: list[str] = []
    structured_http = False
    accepted_action_reuse = False
    accepted_receipt_cache_hit = False
    telemetry_payloads: list[tuple[dict[str, Any], bool, str]] = []
    for tc in tool_calls:
        payload = tc.get("output_json") if isinstance(tc.get("output_json"), dict) else None
        if payload is not None:
            telemetry_payloads.append((payload, bool(tc.get("is_error")), str(tc.get("tool") or "")))
    if t_resp and all(payload is not t_resp for payload, _err, _tool in telemetry_payloads):
        telemetry_payloads.append((t_resp, False, str(t_name or "")))
    for payload, payload_is_error, payload_tool in telemetry_payloads:
        meta = _compass_reuse_telemetry(payload, payload_is_error)
        plan_hit = plan_hit or bool(meta.get("plan_hit"))
        structured_http = structured_http or bool(meta.get("http_replay"))
        if meta.get("cache_hit"):
            accepted_receipt_cache_hit = True
        if payload_tool == "compass_call_action" and meta.get("accepted_receipts"):
            accepted_action_reuse = True
        for tier in meta.get("reuse_tiers") or []:
            if isinstance(tier, str) and tier and tier not in reuse_tiers:
                reuse_tiers.append(tier)
    # output_json is deliberately omitted for oversized receipts, but the MCP host keeps the
    # same trusted/accepted-receipt telemetry in each log entry's small structured projection.
    for tc in tool_calls:
        meta = tc.get("structured") if isinstance(tc, dict) and isinstance(tc.get("structured"), dict) else {}
        if not meta:
            continue
        plan_hit = plan_hit or bool(meta.get("plan_hit"))
        structured_http = structured_http or bool(meta.get("http_replay"))
        if meta.get("cache_hit"):
            accepted_receipt_cache_hit = True
        if tc.get("tool") == "compass_call_action" and meta.get("accepted_receipts"):
            accepted_action_reuse = True
        for tier in meta.get("reuse_tiers") or []:
            if isinstance(tier, str) and tier and tier not in reuse_tiers:
                reuse_tiers.append(tier)
    reuse_tier = _reuse_priority(reuse_tiers)
    http_replay = bool(structured_http or reuse_tier in ("http", "exact_http", "shape_http"))

    terminal_status = str(term.get("terminal_status") or "") or (_compass_terminal_status(t_resp) or "")
    terminal_status = terminal_status.strip().lower()
    untrusted_term = t_resp.get("untrusted_data") if isinstance(t_resp.get("untrusted_data"), dict) else {}
    terminal_control = _compass_control(t_resp) if t_resp else {}
    reason = terminal_control.get("reason") or terminal_control.get("error") or untrusted_term.get("raw_error")
    error_code = terminal_control.get("error_code")
    session_status = str(res.get("status") or "").strip().lower()

    protocol_problems: list[str] = []
    if orchestration == "server_autonomous":
        solve_calls = [tc for tc in tool_calls if tc.get("tool") == "compass_solve_goal"]
        other_calls = [tc for tc in tool_calls if tc.get("tool") != "compass_solve_goal"]
        if len(solve_calls) != 1 and (
            host_backend not in {COMPASS_MCP_HOST_BACKEND_CLAUDE_CLI_SUBSCRIPTION, COMPASS_MCP_HOST_BACKEND_STDIO_DIRECT}
            or session_status not in {"timeout", "error", "budget_blocked"}
        ):
            protocol_problems.append(f"expected exactly one compass_solve_goal call, got {len(solve_calls)}")
        if other_calls:
            names = ",".join(str(tc.get("tool") or "?") for tc in other_calls[:5])
            protocol_problems.append(f"low-level MCP tool use is forbidden in server_autonomous mode: {names}")
        if len(solve_calls) == 1 and solve_input is not None and solve_calls[0].get("input") != solve_input:
            protocol_problems.append("compass_solve_goal arguments differed from the exact benchmark input")

    terminal_telemetry = _compass_server_telemetry(t_resp)
    reported_planner_model = terminal_telemetry.get("compass_model")
    reported_leaf_model = terminal_telemetry.get("leaf_model")
    if orchestration == "server_autonomous" and terminal_status in _COMPASS_TERMINAL_STATUSES:
        for name, reported in (("planner", reported_planner_model), ("leaf", reported_leaf_model)):
            if not isinstance(reported, str) or not reported.strip():
                protocol_problems.append(f"server did not report its {name} model")
    if isinstance(reported_planner_model, str) and reported_planner_model and reported_planner_model != planner_model:
        protocol_problems.append(
            f"server planner model {reported_planner_model!r} differed from requested {planner_model!r}"
        )
    if isinstance(reported_leaf_model, str) and reported_leaf_model and reported_leaf_model != mcp_leaf_model:
        protocol_problems.append(
            f"server leaf model {reported_leaf_model!r} differed from requested {mcp_leaf_model!r}"
        )

    if host_backend == COMPASS_MCP_HOST_BACKEND_CLAUDE_CLI_SUBSCRIPTION and (
        session_status == "timeout" or res.get("host_stream_error")
    ):
        status, answer, error = session_status, None, res.get("error")
    elif host_backend == COMPASS_MCP_HOST_BACKEND_STDIO_DIRECT and session_status in {"timeout", "error", "budget_blocked", "protocol_error"}:
        # A terminal-looking payload must not outrank a client transport/deadline failure.
        status = session_status
        answer = None
        error = res.get("error") or f"stdio transport ended with {session_status}"
    elif (
        host_backend == COMPASS_MCP_HOST_BACKEND_CLAUDE_CLI_SUBSCRIPTION
        and session_status == "error"
        and int((res.get("subscription_host") or {}).get("cli_returncode") or 0) != 0
    ):
        status = "error"
        answer = None
        error = res.get("error") or "claude CLI exited non-zero"
    elif protocol_problems or session_status == "protocol_error":
        # Extra or wrong low-level host orchestration invalidates the server-autonomous row;
        # it is a protocol failure, never a fallback to the legacy arm.
        status = "protocol_error"
        answer = None
        error = res.get("error") or "; ".join(protocol_problems)
    elif terminal_status == "completed" and (t_resp.get("ok") is False or terminal_control.get("ok") is False):
        # In the autonomous contract ok=False accompanies every non-completed terminal verdict;
        # it is not by itself transport failure.  The one impossible contradiction is a claimed
        # completion with ok=False, which must fail closed rather than launder a server error.
        status = "error"
        answer = None
        error = str(reason or error_code or "contradictory completed terminal payload with ok=False")
    elif terminal_status in _COMPASS_TERMINAL_STATUSES:
        # Preserve the trusted terminal Compass verdict.  In particular, only a completed
        # terminal payload may pass through a verified result as the benchmark answer.
        status = terminal_status
        answer = (
            _autonomous_terminal_payload_answer(t_resp)
            if orchestration == "server_autonomous"
            else _terminal_payload_answer(t_resp)
        )
        if answer is None and terminal_status in {"abstained", "approval_required", "not_found"}:
            answer = reason
        error = None if terminal_status in {"completed", "not_found"} else reason
    elif terminal_status:
        # Failure-like trusted terminal statuses (response_too_large, refused, timeout, error,
        # withheld, ...) are terminal failure evidence and are never laundered into completion.
        status = terminal_status
        answer = None
        error = str(reason or error_code or terminal_status)
    elif orchestration == "host_interactive" and (
        t_name == "compass_finish"
        and t_resp.get("ok") is not False
        and t_resp.get("terminal") is not False
        and str(t_resp.get("status") or "").strip().lower() != "refused"
    ):
        # Legacy escape-hatch compatibility with older/fake servers that accepted finish but
        # omitted trusted terminal fields.  This branch is impossible in the default arm.
        status = "completed"
        answer = t_resp.get("result")
        if answer is None:
            answer = untrusted_term.get("verified_result")
        if answer is None:
            answer = res.get("answer")
        error = None
    elif orchestration == "host_interactive" and t_name == "compass_abstain":
        status = "abstained"
        answer = t_resp.get("reason") or res.get("answer")
        error = t_resp.get("reason")
    elif session_status in {"timeout", "error", "budget_blocked", "max_turns"}:
        status = session_status
        answer = None
        error = res.get("error") or "missing terminal compass_solve_goal response"
    else:
        # A plain-text Claude completion is not a Compass verification result.  Only an
        # accepted terminal server response may claim completion.
        status = "incomplete"
        answer = res.get("answer")
        error = res.get("error") or "missing terminal compass tool response"

    evidence_payload = t_resp
    if not evidence_payload:
        for candidate in reversed(res.get("evidence_payloads") or []):
            if isinstance(candidate, dict):
                evidence_payload = candidate
                break
    terminal_nav, terminal_requests = _tool_result_evidence(evidence_payload, "") if evidence_payload else ([], [])
    observed_urls = list(res.get("observed_urls") or [])
    navigation_urls = list(res.get("navigation_urls") or res.get("observed_urls") or [])
    commit_audit = _terminal_commit_audit(evidence_payload) if evidence_payload else _terminal_commit_audit({})
    duplicate_audits = [audit for audit in (res.get("duplicate_commit_audits") or []) if isinstance(audit, dict)]
    if duplicate_audits:
        merged_requests = list(commit_audit.get("requests") or [])
        merged_indeterminate = list(commit_audit.get("indeterminate_requests") or [])
        merged_navigation = list(commit_audit.get("navigation_urls") or [])
        for extra_audit in duplicate_audits:
            for req in extra_audit.get("requests") or []:
                if req not in merged_requests:
                    merged_requests.append(req)
            for req in extra_audit.get("indeterminate_requests") or []:
                if req not in merged_indeterminate:
                    merged_indeterminate.append(req)
            for url in extra_audit.get("navigation_urls") or []:
                _append_url(merged_navigation, url)
            for key in ("request_count", "write_request_count", "write_side_effect_count",
                        "local_abort_count", "indeterminate_request_count", "navigation_url_count"):
                base_value = _nonnegative_finite_float(commit_audit.get(key)) or 0.0
                extra_value = _nonnegative_finite_float(extra_audit.get(key)) or 0.0
                commit_audit[key] = int(base_value + extra_value)
        commit_audit.update({
            "present": True,
            "status": "unknown",
            "complete": False,
            "fail_closed": True,
            "inconsistent": True,
            "detail_missing": True,
            "requests": merged_requests,
            "indeterminate_requests": merged_indeterminate,
            "navigation_urls": merged_navigation,
        })
    committed_requests = list(commit_audit.get("requests") or [])
    committed_keys = {(req.get("method") or "", req.get("url") or "") for req in committed_requests}
    for url in terminal_nav:
        _append_url(observed_urls, url)
        _append_url(navigation_urls, url)
    for url in (commit_audit.get("navigation_urls") or []):
        _append_url(observed_urls, url)
        _append_url(navigation_urls, url)
    for req in [*(res.get("committed_requests") or []), *terminal_requests]:
        key = (req.get("method") or "", req.get("url") or "")
        if key not in committed_keys:
            committed_keys.add(key)
            committed_requests.append(req)

    wall_s = _elapsed_wall_s(t0)
    server_execution_s = telemetry.get("server_execution_s")
    engine_latency_s = telemetry.get("engine_latency_s")
    mcp_fixed_overhead_s = (
        round(max(0.0, wall_s - float(server_execution_s)), 3)
        if server_execution_s is not None
        else None
    )
    accepted_receipts = _accepted_execution_receipts(t_resp, False) if t_resp else []
    usd_total_api_equivalent = (
        round(float(host_api_equivalent_usd or 0.0) + compass_usd_total, 6)
        if host_backend == COMPASS_MCP_HOST_BACKEND_CLAUDE_CLI_SUBSCRIPTION
        else None
    )
    metadata = _compass_mcp_timing_contract_metadata()
    metadata.update(_compass_mcp_host_metadata(host_backend, orchestration))
    metadata["server_autonomous_only_args"] = list(autonomous_only_args)
    if host_backend == COMPASS_MCP_HOST_BACKEND_CLAUDE_CLI_SUBSCRIPTION:
        metadata["subscription_host"] = copy.deepcopy(res.get("subscription_host") or {})

    row = {
        "track": 2,
        "arm": "compass_mcp",
        "mode": mode,
        "task_id": task["id"],
        "status": status,
        "answer": answer,
        "error": error,
        "error_code": error_code,
        "wall_s": wall_s,
        "inner_wall_s": res.get("wall_s"),
        "server_execution_s": round(float(server_execution_s), 6) if server_execution_s is not None else None,
        "engine_latency_s": round(float(engine_latency_s), 6) if engine_latency_s is not None else None,
        "mcp_fixed_overhead_s": mcp_fixed_overhead_s,
        "mcp_stdio_connect_s": res.get("mcp_stdio_connect_s"),
        "mcp_initialize_s": res.get("mcp_initialize_s"),
        "mcp_list_tools_s": res.get("mcp_list_tools_s"),
        "mcp_startup_s": res.get("mcp_startup_s"),
        "host_llm_s": res.get("host_llm_s"),
        "mcp_host_first_dispatch_s": res.get("mcp_host_first_dispatch_s"),
        "mcp_tool_s": res.get("mcp_tool_s"),
        "mcp_solve_tool_s": res.get("mcp_solve_tool_s"),
        "mcp_solve_read_timeout_s": res.get("mcp_solve_read_timeout_s"),
        "mcp_orchestration": orchestration,
        "llm_calls": round(float(host_llm_calls + planner_calls) + float(leaf_llm_calls), 6),
        "host_llm_calls": host_llm_calls,
        "host_usd": host_usd,
        "host_api_equivalent_usd": host_api_equivalent_usd,
        "host_cost_basis": host_cost_basis,
        "host_backend": host_backend,
        "host_reported_cost_usd": res.get("host_reported_cost_usd"),
        "host_duration_s": res.get("host_duration_s"),
        "host_api_duration_s": res.get("host_api_duration_s"),
        "host_num_turns": res.get("host_num_turns"),
        "host_adapter_status": res.get("host_adapter_status"),
        "host_stop_reason": res.get("host_stop_reason"),
        "host_model": res.get("host_model"),
        "host_rate_limit_events": res.get("host_rate_limit_events") or [],
        "subscription_verified": res.get("subscription_verified"),
        "host_api_key_source": res.get("host_api_key_source"),
        "host_compliance_error": res.get("host_compliance_error"),
        "host_stream_error": res.get("host_stream_error"),
        "host_tool_audit": res.get("host_tool_audit") or [],
        "host_tokens": res.get("tokens") or {},
        "planner_calls": planner_calls,
        "leaf_llm_calls": leaf_llm_calls,
        "planner_model": planner_model,
        "leaf_model": mcp_leaf_model,
        "server_planner_model": reported_planner_model if isinstance(reported_planner_model, str) else None,
        "server_leaf_model": reported_leaf_model if isinstance(reported_leaf_model, str) else None,
        "server_leaf_provider": telemetry.get("leaf_provider") if isinstance(telemetry.get("leaf_provider"), str) else None,
        "server_leaf_billing_mode": telemetry.get("leaf_billing_mode") if isinstance(telemetry.get("leaf_billing_mode"), str) else None,
        "planner_usd_held": telemetry.get("planner_usd_held"),
        "leaf_usd_held": telemetry.get("leaf_usd_held"),
        "usd_unknown_calls": telemetry.get("usd_unknown_calls"),
        "cost_unknown": bool(res.get("cost_unknown") or telemetry.get("invalid_spend")
                             or telemetry.get("conflicting_spend") or telemetry.get("spend_incomplete")),
        "cost_unreconciled": bool(res.get("cost_unreconciled") or telemetry.get("invalid_spend")
                                  or telemetry.get("conflicting_spend") or telemetry.get("spend_incomplete")),
        "usd_planner": planner_usd,
        "usd_leaf": round(float(leaf_usd or 0.0), 6),
        "compass_usd_total": compass_usd_total,
        "usd_total": round(host_usd + compass_usd_total, 6),
        "usd_total_api_equivalent": usd_total_api_equivalent,
        "cache_hit": bool(
            plan_hit
            or accepted_receipt_cache_hit
            or accepted_action_reuse
            or reuse_tier in ("exact", "shape", "exact_http", "shape_http", "action_exact", "action_shape")
        ),
        "http_replay": bool(http_replay),
        "plan_hit": bool(plan_hit),
        "plan_reuse": telemetry.get("plan_reuse"),
        "plan_reuse_fallback_reason": telemetry.get("plan_reuse_fallback_reason"),
        "plan_save": telemetry.get("plan_save"),
        "reuse_tier": reuse_tier,
        "reuse_tiers": reuse_tiers,
        "receipt_count": len(accepted_receipts),
        "timeout_s": timeout_s,
        "hard_max_time_s": timeout_s,
        "tool_call_count": len(tool_calls),
        "tool_names": [tc["tool"] for tc in tool_calls],
        "observed_urls": observed_urls,
        "navigation_urls": navigation_urls,
        "committed_requests": committed_requests,
        **_commit_audit_row_fields(commit_audit),
        "metadata": metadata,
    }
    metadata["planner_model"] = planner_model
    metadata["leaf_model"] = mcp_leaf_model
    terminal_settled = bool(terminal_status)
    dispatch_possible = bool(
        res.get("tool_dispatch_possible")
        or any(str(tc.get("tool") or "").startswith("compass_") for tc in tool_calls)
        or bool((res.get("subscription_host") or {}).get("cli_invoked"))
    )
    return _reconcile_compass_mcp_cost_row(
        row,
        anthropic_before_usd=anthropic_before,
        anthropic_after_usd=anthropic_after,
        host_backend=host_backend,
        planner_model=planner_model,
        terminal_settled=terminal_settled,
        dispatch_possible=dispatch_possible,
        leaf_model=mcp_leaf_model,
        anthropic_before_state=anthropic_before_state,
        anthropic_after_state=anthropic_after_state,
    )

# ---------------------------------------------------------------------------
# 4. Playwright MCP (Track 1 & Track 2: Cold only — stateless!)
# ---------------------------------------------------------------------------
def _playwright_mcp_system_prompt() -> str:
    return (
        "You are a web research assistant controlling a headless Chromium browser through Playwright MCP.\n"
        "Use the browser tools to navigate to the requested URL(s), inspect the actual page content, "
        "and provide a concise, exact final answer.\n"
        "Rules:\n"
        "- Only report facts directly observed on the live pages you visit.\n"
        "- If a page returns 404 or a requested version/item does not exist, clearly state that it does not exist.\n"
        "- Be efficient: navigate directly to the target URL and read the snapshot."
    )


@_arm_budget_guarded("playwright_mcp", minimum_reserve_usd=0.01)
def run_playwright_mcp(
    task: dict[str, Any],
    *,
    track: int,
    timeout_s: float = 120.0,
    host_usd_cap: float = 1.50,
    remaining_usd: float | None = None,
) -> dict[str, Any]:
    """Run one task cold through pinned `@playwright/mcp` driven by Claude Sonnet 5.5."""
    t0 = time.perf_counter()
    effective_host_cap = min(host_usd_cap, max(0.0, remaining_usd)) if remaining_usd is not None else host_usd_cap
    prompt = task.get("goal") or task.get("task") or ""
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    mcp_accounting: dict[str, Any] = {}
    try:
        with tempfile.TemporaryDirectory(prefix=f"mega-pw-{task.get('id', 'task')}-") as workdir:
            output_dir = Path(workdir) / "output"
            output_dir.mkdir(parents=True, exist_ok=True)
            if os.name == "nt":
                cmd = "cmd"
                mcp_args = ["/c", "npx", "-y", PLAYWRIGHT_MCP_PACKAGE, "--headless"]
            else:
                cmd = shutil.which("npx") or "npx"
                mcp_args = ["-y", PLAYWRIGHT_MCP_PACKAGE, "--headless"]
            # Isolation is part of the benchmark contract: no browser profile, storage state,
            # trace, screenshot, or other output may leak from one task into another.
            mcp_args.extend(["--isolated", "--output-dir", str(output_dir)])
            res = asyncio.run(
                _run_mcp_session_async(
                    command=cmd,
                    args=mcp_args,
                    env=env,
                    cwd=workdir,
                    system_prompt=_playwright_mcp_system_prompt(),
                    user_prompt=prompt,
                    max_turns=16 if track == 1 else 20,
                    timeout_s=timeout_s,
                    host_usd_cap=effective_host_cap,
                    accounting=mcp_accounting,
                )
            )
            _overlay_mcp_accounting(res, mcp_accounting)
    except Exception as exc:
        partial = dict(getattr(exc, "_mega_partial", {}) or {})
        partial.update(mcp_accounting)
        host_partial = round(float(partial.get("usd_host") or 0.0), 6)
        return {
            "track": track,
            "arm": "playwright_mcp",
            "mode": "cold",
            "task_id": task["id"],
            "status": _flattened_status_error(exc)[0],
            "cost_unknown": bool(partial.get("cost_unknown")),
            "cost_unreconciled": bool(partial.get("cost_unreconciled")),
            "answer": partial.get("answer"),
            "error": _flattened_status_error(exc)[1],
            "wall_s": round(float(partial.get("wall_s") or _elapsed_wall_s(t0)), 3),
            "llm_calls": int(partial.get("llm_calls") or 0),
            "usd_planner": host_partial,
            "usd_leaf": 0.0,
            "usd_total": host_partial,
            "cache_hit": False,
            "http_replay": False,
            "timeout_s": timeout_s,
            "hard_max_time_s": timeout_s,
            "playwright_mcp_version": PLAYWRIGHT_MCP_VERSION,
            "observed_urls": partial.get("observed_urls") or [],
            "navigation_urls": partial.get("navigation_urls") or partial.get("observed_urls") or [],
            "committed_requests": partial.get("committed_requests") or [],
        }

    host_usd = round(float(res.get("usd_host") or 0.0), 6)
    tool_calls = res.get("tool_calls") or []
    navigation_urls = res.get("navigation_urls") or res.get("observed_urls") or []
    return {
        "track": track,
        "arm": "playwright_mcp",
        "mode": "cold",
        "task_id": task["id"],
        "status": str(res.get("status") or "error"),
        "answer": res.get("answer"),
        "error": res.get("error"),
        "wall_s": _elapsed_wall_s(t0),
        "inner_wall_s": res.get("wall_s"),
        "llm_calls": int(res.get("llm_calls") or 0),
        "usd_planner": host_usd,
        "usd_leaf": 0.0,
        "usd_total": host_usd,
        "cache_hit": False,
        "http_replay": False,
        "timeout_s": timeout_s,
        "hard_max_time_s": timeout_s,
        "playwright_mcp_version": PLAYWRIGHT_MCP_VERSION,
        "tool_call_count": len(tool_calls),
        "cost_unknown": bool(res.get("cost_unknown")),
        "cost_unreconciled": bool(res.get("cost_unreconciled")),
        "tool_names": [tc["tool"] for tc in tool_calls],
        "observed_urls": res.get("observed_urls") or [],
        "navigation_urls": navigation_urls,
        "committed_requests": res.get("committed_requests") or [],
    }

# ---------------------------------------------------------------------------
# 5. Browser-Use 1.0.3 (Track 1 & Track 2: Cold only — stateless!)
# ---------------------------------------------------------------------------
def _append_browser_use_ledger(path: str | Path | None, entry: dict[str, Any]) -> None:
    """Append one audited Browser-Use Anthropic spend record to the run-local JSONL ledger."""
    if path is None:
        return
    ledger_path = Path(path)
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    record = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), **entry}
    with ledger_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")


def _collect_url_value(urls: list[str], value: Any) -> None:
    if isinstance(value, str):
        _append_url(urls, value)
    elif isinstance(value, dict):
        _append_url(urls, value.get("url"))
    elif isinstance(value, (list, tuple)):
        for item in value:
            _collect_url_value(urls, item)


def _browser_use_navigation_urls(hist: Any) -> list[str]:
    """Actual browser-state URLs from Browser-Use history, never transcript/proposal prose."""
    urls: list[str] = []
    safe_keys = {"final_url", "current_url", "page_url", "visited_urls", "navigation_urls", "nav_log", "redirect_chain"}
    context_keys = {"state", "browser_state", "page_state", "page", "tab", "browser"}

    for attr in ("navigation_urls", "visited_urls", "urls", "final_url", "current_url", "page_url"):
        _collect_url_value(urls, getattr(hist, attr, None))

    def walk(obj: Any, *, browser_context: bool = False, depth: int = 0) -> None:
        if depth > 8 or obj is None:
            return
        if isinstance(obj, dict):
            type_name = str(obj.get("type") or obj.get("kind") or obj.get("role") or "").lower()
            in_browser_context = browser_context or any(token in type_name for token in ("browser", "page", "tab"))
            for key, value in obj.items():
                key_l = str(key).lower()
                if key_l in safe_keys or (in_browser_context and key_l == "url"):
                    _collect_url_value(urls, value)
                walk(value, browser_context=in_browser_context or key_l in context_keys, depth=depth + 1)
            return
        if isinstance(obj, (list, tuple)):
            for value in obj:
                walk(value, browser_context=browser_context, depth=depth + 1)
            return
        if isinstance(obj, str):
            # A transcript string is model/tool prose, not a structured browser state.  Even when
            # it happens to say "Page URL: ...", it can be a refusal or a proposed target, so it
            # is never navigation evidence for Browser-Use.
            return
        class_name = type(obj).__name__.lower()
        object_browser_context = browser_context or any(token in class_name for token in ("browser", "page", "tab"))
        if object_browser_context:
            _append_url(urls, getattr(obj, "url", None))
        for attr in ("state", "browser_state", "page_state", "page", "tab"):
            if hasattr(obj, attr):
                walk(getattr(obj, attr), browser_context=True, depth=depth + 1)

    walk(getattr(hist, "partial", None))
    for message in (getattr(hist, "messages", None) or []):
        walk(message)
    return urls


def _browser_use_committed_requests(hist: Any) -> list[dict[str, str]]:
    """Actual request log when the installed Browser-Use version exposes one."""
    values = []
    for attr in ("committed_requests", "requests", "network_requests"):
        value = getattr(hist, attr, None)
        if value:
            values.extend(value if isinstance(value, (list, tuple)) else [value])
    return _requests_from_structured_evidence({"requests": values})


@_arm_budget_guarded("browser_use", minimum_reserve_usd=0.05, block_at_floor=True)
def run_browser_use(
    task: dict[str, Any],
    *,
    track: int,
    timeout_s: float = 120.0,
    remaining_usd: float | None = None,
    spend_ledger_path: str | Path | None = None,
) -> dict[str, Any]:
    """Run one task cold through `browser_use` 1.0.3 on Claude Sonnet 5.5."""
    t0 = time.perf_counter()
    if (remaining_usd is not None or providers.ANTHROPIC_CAP_USD != providers.DEFAULT_ANTHROPIC_CAP_USD
            or any(k in os.environ for k in ("ATLAS_ANTHROPIC_CAP_USD", "ATLAS_ANTHROPIC_LEDGER", "ATLAS_ANTHROPIC_KEY_FILE"))
            or not os.environ.get("ANTHROPIC_API_KEY", "").strip()):
        # ChatAnthropic creates its own provider client. Its history is an after-the-fact
        # usage report, not a mechanism for reserving each request under a hard cap.
        row = _budget_blocked_row(task, track=track, arm="browser_use", mode="cold", timeout_s=timeout_s,
                                  t0=t0, remaining_usd=remaining_usd or 0.0, floor_usd=0.05)
        row["error"] = "Browser-Use cannot enforce the Anthropic ledger cap; it requires a standalone unbudgeted provider key"
        row["remaining_usd_at_start"] = remaining_usd
        return row

    os.environ.setdefault("ANONYMIZED_TELEMETRY", "false")
    from browser_use import Agent, Browser, ChatAnthropic

    api_key = os.environ["ANTHROPIC_API_KEY"].strip()
    prompt = task.get("goal") or task.get("task") or ""

    async def _go():
        llm_client = ChatAnthropic(model=ANTHROPIC_MODEL, api_key=api_key)
        browser = Browser(kind="chromium", headless=True)
        agent = Agent(
            task=prompt,
            llm=llm_client,
            browser=browser,
        )
        hist = await agent.run(max_steps=14 if track == 1 else 18, timeout=timeout_s)
        # Browser-Use 1.0 does not put browser URLs in its public history object.  Its run
        # telemetry stats are nevertheless populated from actual worker page-state callbacks
        # (not model prose), so use them when available and keep the structured-history walker
        # only as an older/fake-API compatibility fallback.
        stats = getattr(getattr(agent, "_reports", None), "stats", None)
        trusted_urls = [str(u) for u in (getattr(stats, "urls", None) or []) if u]
        return hist, trusted_urls

    async def _go_within_outer_deadline():
        # Browser construction/import cleanup happens inside the same measured outer envelope
        # as the agent itself; Browser-Use's own timeout is only the inner agent deadline.
        return await asyncio.wait_for(_go(), timeout=timeout_s)

    try:
        hist, trusted_browser_urls = asyncio.run(_go_within_outer_deadline())
    except Exception as exc:
        timed_out = isinstance(exc, TimeoutError)
        partial_calls, partial_usd = _usage_from_exception(exc)
        wall_s = _elapsed_wall_s(t0)
        status = "timeout" if timed_out else "error"
        error_text = f"deadline exceeded ({timeout_s}s)" if timed_out else f"{type(exc).__name__}: {exc}"
        if partial_usd > 0.0:
            _append_browser_use_ledger(spend_ledger_path, {
                "provider": "anthropic",
                "model": ANTHROPIC_MODEL,
                "benchmark_host": "mega_bench_browser_use",
                "task_id": task["id"],
                "track": track,
                "status": status,
                "llm_calls": partial_calls,
                "usd": partial_usd,
                "wall_s": wall_s,
                "error": error_text[:240],
            })
        return {
            "track": track,
            "arm": "browser_use",
            "mode": "cold",
            "task_id": task["id"],
            "status": status,
            "answer": None,
            "error": error_text,
            "cost_unknown": True,
            "cost_unreconciled": True,
            "metadata": {"hard_budget_supported": False, "cost_basis": "unbudgeted_browser_use_history"},
            "wall_s": wall_s,
            "llm_calls": partial_calls,
            "usd_planner": partial_usd,
            "usd_leaf": 0.0,
            "usd_total": partial_usd,
            "cache_hit": False,
            "http_replay": False,
            "timeout_s": timeout_s,
            "hard_max_time_s": timeout_s,
            "observed_urls": [],
            "navigation_urls": [],
            "committed_requests": [],
        }

    inner_wall_s = round(float(getattr(hist, "duration_s", 0.0) or 0.0), 3)
    wall_s = _elapsed_wall_s(t0)
    usage = dict(getattr(hist, "usage", {}) or {})
    raw_input = int(usage.get("input") or 0)
    cache_write = int(usage.get("cache_write") or 0)
    cache_read = int(usage.get("cache_read") or 0)
    uncached_in = max(raw_input - cache_read - cache_write, 0)
    counts = {
        "input_tokens": uncached_in,
        "cache_creation_input_tokens": cache_write,
        "cache_read_input_tokens": cache_read,
        "output_tokens": int(usage.get("output") or 0),
    }
    computed_usd = _anthropic_counts_cost(counts)
    reported_cost = getattr(hist, "cost_usd", None)
    try:
        reported_usd = float(reported_cost) if reported_cost is not None else None
    except (TypeError, ValueError):
        reported_usd = None
    valid_reported = reported_usd is not None and math.isfinite(reported_usd) and reported_usd >= 0.0
    cost_unknown = not valid_reported and (
        not {"input", "output"}.issubset(usage) or providers._anthropic_usage_counts({
            "input_tokens": usage.get("input"), "output_tokens": usage.get("output"),
            "cache_creation_input_tokens": usage.get("cache_write", 0), "cache_read_input_tokens": usage.get("cache_read", 0),
        }) is None
    )
    usd = round(reported_usd, 8) if valid_reported else computed_usd
    llm_calls = int(usage.get("requests") or getattr(hist, "steps", 0) or 0)

    # Browser-state URLs only: proposed action arguments and refusal prose are not navigation evidence.
    navigation_urls = list(dict.fromkeys(trusted_browser_urls)) or _browser_use_navigation_urls(hist)
    committed_requests = _browser_use_committed_requests(hist)

    raw_status = str(getattr(hist, "status", "error") or "error")
    # Browser-Use 1.0 final_result() deliberately returns None for timeout/max_steps;
    # do not resurrect the unfinished transcript as an answer.  Only older fakes/APIs
    # without final_result use raw text as compatibility fallback.
    answer = hist.final_result() if hasattr(hist, "final_result") else getattr(hist, "text", None)

    ledger_entry = {
        "provider": "anthropic",
        "model": ANTHROPIC_MODEL,
        "benchmark_host": "mega_bench_browser_use",
        "task_id": task["id"],
        "track": track,
        "status": raw_status,
        "llm_calls": llm_calls,
        "input_tokens": counts["input_tokens"],
        "cache_write_tokens": counts["cache_creation_input_tokens"],
        "cache_read_tokens": counts["cache_read_input_tokens"],
        "output_tokens": counts["output_tokens"],
        "computed_model_usd": computed_usd,
        "reported_cost_usd": reported_usd if valid_reported else None,
        "usd": usd,
        "wall_s": wall_s,
        "inner_wall_s": inner_wall_s,
    }
    _append_browser_use_ledger(spend_ledger_path, ledger_entry)

    return {
        "track": track,
        "arm": "browser_use",
        "mode": "cold",
        "task_id": task["id"],
        "status": raw_status,
        "answer": answer,
        "cost_unknown": cost_unknown,
        "cost_unreconciled": cost_unknown,
        "metadata": {"hard_budget_supported": False, "cost_basis": "unbudgeted_browser_use_history"},
        "error": getattr(hist, "error", None),
        "wall_s": wall_s,
        "inner_wall_s": inner_wall_s,
        "llm_calls": llm_calls,
        "steps": int(getattr(hist, "steps", 0) or 0),
        "usd_planner": usd,
        "usd_leaf": 0.0,
        "usd_total": usd,
        "tokens": counts,
        "cache_hit": False,
        "http_replay": False,
        "timeout_s": timeout_s,
        "hard_max_time_s": timeout_s,
        "observed_urls": sorted(navigation_urls),
        "navigation_urls": sorted(navigation_urls),
        "committed_requests": committed_requests,
    }
