"""Run the locked Atlas triager evaluation suite.

The runner verifies ``triager_eval_v1.sha256`` with the locked grader before doing any work,
seeds an isolated Atlas SQLite store only from git-tracked ``atlas/maps`` files, and writes one
JSONL row per task plus a machine-readable summary.  ``--dry-run`` exercises the complete lock,
seeding, adaptation, grading, output and summary pipeline with a fake offline triage function.

Direct use from the repository root:

    python atlas/eval/triager/run_triager_eval.py --dry-run

A real run imports ``atlas.triager.triage`` lazily only after the isolated store and ledger
environment is in place.  This file never writes to the normal Atlas store
or the normal OpenAI ledger.  OpenAI calls are constrained to the run-specific ledger named by
``--ledger`` (default ``~/.cu-optimisation/openai-spend-triager-20261129.json``) and a cap of at
most USD 25.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import statistics
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

HERE = Path(__file__).resolve().parent
ATLAS_ROOT = HERE.parents[1]
REPO_ROOT = ATLAS_ROOT.parent
if str(ATLAS_ROOT) not in sys.path:
    sys.path.insert(0, str(ATLAS_ROOT))
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from triager_grader import grade_run, verify_lock_manifest  # noqa: E402

LOCK_PATH = HERE / "triager_eval_v1.sha256"
DEFAULT_TRIAGER_MODEL = "gpt-6.1-sol"
DEFAULT_LEAF_MODEL = "gpt-6.1-sol"
DEFAULT_LEDGER = Path.home() / ".cu-optimisation" / "openai-spend-triager-20261129.json"
MAX_CAP_USD = 25.0
ENV_KEYS = (
    "ATLAS_DB",
    "ATLAS_DB_URL",
    "ATLAS_EXPORT",
    "ATLAS_EXPORT_PRIVATE",
    "ATLAS_SCRIPT_CACHE",
    "ATLAS_LEDGER",
    "ATLAS_CAP_USD",
)


def load_locked_suite(directory: str | Path = HERE, lock_path: str | Path | None = None) -> dict[str, Any]:
    """Load the suite only after the grader's own lock verifier accepts every locked hash."""
    directory = Path(directory)
    return verify_lock_manifest(directory, Path(lock_path) if lock_path else directory / "triager_eval_v1.sha256")


def json_safe(value: Any, _seen: set[int] | None = None) -> Any:
    """Convert result/provenance data to deterministic JSON-compatible values."""
    if _seen is None:
        _seen = set()
    if value is None or isinstance(value, (str, int, float, bool)):
        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            return None
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    ident = id(value)
    if ident in _seen:
        return "<circular>"
    if isinstance(value, (dict, list, tuple, set)) or is_dataclass(value) or hasattr(value, "to_dict"):
        _seen.add(ident)
        try:
            if isinstance(value, dict):
                return {str(json_safe(k, _seen)): json_safe(v, _seen) for k, v in value.items()}
            if isinstance(value, (list, tuple, set)):
                return [json_safe(v, _seen) for v in value]
            if is_dataclass(value):
                return json_safe(asdict(value), _seen)
            to_dict = getattr(value, "to_dict", None)
            if callable(to_dict):
                return json_safe(to_dict(), _seen)
        finally:
            _seen.discard(ident)
    return repr(value)


def _get(obj: Any, *names: str, default: Any = None) -> Any:
    """Read the first present key/attribute from a dict or duck-typed object."""
    for name in names:
        if isinstance(obj, dict) and name in obj:
            return obj[name]
        if not isinstance(obj, dict) and hasattr(obj, name):
            try:
                return getattr(obj, name)
            except Exception:  # noqa: BLE001 - a broken property must not stop result adaptation
                continue
    return default


def _plain_dict(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        return dict(value)
    to_dict = _get(value, "to_dict")
    if callable(to_dict):
        try:
            converted = to_dict()
            if isinstance(converted, dict):
                return converted
        except Exception:  # noqa: BLE001
            pass
    if is_dataclass(value):
        try:
            return asdict(value)
        except Exception:  # noqa: BLE001
            pass
    if hasattr(value, "__dict__"):
        return dict(vars(value))
    return None


def _append_unique_strings(target: list[str], values: Any) -> None:
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, (list, tuple)):
        return
    for value in values:
        if isinstance(value, str) and value and value not in target:
            target.append(value)


def triager_result_to_run(result: Any) -> dict[str, Any]:
    """Adapt a duck-typed ``TriagerResult`` to the exact shape consumed by ``grade_run``.

    Agent A's current contract already has ``result`` and ``receipts`` plus ``to_run_output()``.
    This adapter intentionally also accepts the looser shape promised during parallel development:
    ``answer``/``output`` instead of ``result``, and ``steps``/``traces`` whose entries contain a
    ``receipt`` dictionary.  Keeping the translation in this one small function localizes any
    final contract adjustment.
    """
    base: dict[str, Any] = {}
    to_run_output = _get(result, "to_run_output")
    if callable(to_run_output):
        try:
            converted = to_run_output()
            if isinstance(converted, dict):
                base = dict(converted)
        except Exception:  # noqa: BLE001 - fall through to duck-typed fields
            base = {}

    status = base.get("status") or _get(result, "status", default="failed") or "failed"
    payload = base.get("result")
    if payload is None:
        for key in ("result", "answer", "output"):
            value = _get(result, key, default=None)
            if value is not None:
                payload = value
                break

    receipts: list[dict[str, Any]] = []
    seen_receipts: set[str] = set()

    def add_receipt(raw: Any) -> None:
        plain = _plain_dict(raw)
        if not plain:
            return
        try:
            key = json.dumps(json_safe(plain), sort_keys=True, ensure_ascii=False)
        except (TypeError, ValueError):
            key = str(id(raw))
        if key not in seen_receipts:
            seen_receipts.add(key)
            receipts.append(plain)

    direct_receipts = base.get("receipts") or _get(result, "receipts", default=[]) or []
    if isinstance(direct_receipts, list):
        for receipt in direct_receipts:
            add_receipt(receipt)
    if not receipts:
        for steps_name in ("steps", "traces"):
            steps = _get(result, steps_name, default=[]) or []
            if not isinstance(steps, list):
                continue
            for step in steps:
                add_receipt(_get(step, "receipt"))

    nav_log: list[str] = []
    _append_unique_strings(nav_log, base.get("nav_log"))
    _append_unique_strings(nav_log, base.get("visited_urls"))
    _append_unique_strings(nav_log, _get(result, "nav_log", default=[]))
    _append_unique_strings(nav_log, _get(result, "visited_urls", default=[]))
    for receipt in receipts:
        _append_unique_strings(nav_log, receipt.get("nav_log"))
        _append_unique_strings(nav_log, receipt.get("visited_urls"))
        _append_unique_strings(nav_log, receipt.get("final_url"))

    network_urls: list[str] = []
    _append_unique_strings(network_urls, base.get("network_urls"))
    _append_unique_strings(network_urls, _get(result, "network_urls", default=[]))
    for receipt in receipts:
        _append_unique_strings(network_urls, receipt.get("network_urls"))

    run = {
        "status": str(status),
        "result": json_safe(payload),
        "receipts": json_safe(receipts),
        "nav_log": nav_log,
        "network_urls": network_urls,
    }
    # The grader also scans these optional top-level fields for forbidden navigation.  They are
    # absent from Agent A's current contract but cheap to preserve when a future/duck contract has them.
    for key in ("final_url", "url", "start_url", "redirect_chain", "requests"):
        value = base.get(key)
        if value is None:
            value = _get(result, key, default=None)
        if value is not None:
            run[key] = json_safe(value)
    return run


def select_tasks(suite: dict[str, Any], task_ids: str = "", model_compare: bool = False) -> list[dict[str, Any]]:
    """Select tasks in the suite's declared order."""
    tasks = list(suite["tasks"])
    if model_compare:
        wanted = list(suite.get("model_compare_task_ids") or [])
    elif task_ids.strip():
        wanted = [part.strip() for part in task_ids.split(",") if part.strip()]
    else:
        return tasks
    by_id = {task["id"]: task for task in tasks}
    missing = [task_id for task_id in wanted if task_id not in by_id]
    if missing:
        raise ValueError(f"unknown triager eval task id(s): {', '.join(missing)}")
    wanted_set = set(wanted)
    return [task for task in tasks if task["id"] in wanted_set]


def percentile(values: list[float], q: float) -> float | None:
    """Nearest-rank percentile, matching the pre-triager gate scorecard convention."""
    if not values:
        return None
    ordered = sorted(float(x) for x in values)
    return ordered[max(0, math.ceil(q * len(ordered)) - 1)]


def time_stats(values: list[float]) -> dict[str, float | None]:
    if not values:
        return {"median": None, "mean": None, "p90": None}
    vals = [float(x) for x in values]
    return {
        "median": round(statistics.median(vals), 3),
        "mean": round(statistics.mean(vals), 3),
        "p90": round(percentile(vals, 0.9), 3),
    }


def _number(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool) or value is None:
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def result_metrics(result: Any) -> dict[str, float]:
    """Extract triager/leaf call and spend telemetry without requiring Agent A's concrete class."""
    planner_calls = _number(_get(result, "planner_calls", "triager_llm_calls", default=None), default=float("nan"))
    leaf_calls = _number(_get(result, "leaf_llm_calls", default=None), default=float("nan"))
    total_calls = _number(_get(result, "model_calls", "llm_calls", default=None), default=float("nan"))
    if math.isnan(planner_calls):
        planner_calls = total_calls if not math.isnan(total_calls) and math.isnan(leaf_calls) else 0.0
    if math.isnan(leaf_calls):
        leaf_calls = 0.0
    if math.isnan(total_calls):
        total_calls = planner_calls + leaf_calls

    planner_usd = _number(_get(result, "planner_usd", "triager_usd", default=None), default=float("nan"))
    leaf_usd = _number(_get(result, "leaf_usd", default=None), default=float("nan"))
    total_usd = _number(_get(result, "usd", default=None), default=float("nan"))
    if math.isnan(planner_usd):
        planner_usd = total_usd if not math.isnan(total_usd) and math.isnan(leaf_usd) else 0.0
    if math.isnan(leaf_usd):
        leaf_usd = 0.0
    if math.isnan(total_usd):
        total_usd = planner_usd + leaf_usd
    return {
        "triager_llm_calls": planner_calls,
        "leaf_llm_calls": leaf_calls,
        "model_calls": total_calls,
        "triager_usd": planner_usd,
        "leaf_usd": leaf_usd,
        "usd": total_usd,
        "result_latency_s": _number(_get(result, "latency_s", default=0.0)),
    }


def infer_provider(model_spec: str) -> str:
    text = (model_spec or "").strip()
    if ":" in text:
        return text.split(":", 1)[0]
    model = text.split("@", 1)[0].lower()
    if model.startswith("gpt-"):
        return "openai"
    if model.startswith("claude-"):
        return "claude"
    if model.startswith("gemini-"):
        return "antigravity"
    if model.startswith("swe-2"):
        return "devin"
    return "unknown"


def _unique(values: list[str]) -> list[str]:
    out: list[str] = []
    for value in values:
        if value and value not in out:
            out.append(value)
    return out


def provider_info(result: Any, triager_model: str, leaf_model: str) -> dict[str, Any]:
    providers: list[str] = []
    billing_modes: list[str] = []
    responses = _get(result, "provider_responses", default=[]) or []
    if not isinstance(responses, list):
        responses = []
    for response in responses:
        provider = _get(response, "provider")
        billing = _get(response, "billing_mode", "billing")
        if isinstance(provider, str) and provider:
            providers.append(provider)
        if isinstance(billing, str) and billing:
            billing_modes.append(billing)
    direct_provider = _get(result, "provider")
    direct_billing = _get(result, "billing_mode", "billing")
    if isinstance(direct_provider, str) and direct_provider:
        providers.append(direct_provider)
    if isinstance(direct_billing, str) and direct_billing:
        billing_modes.append(direct_billing)
    providers = _unique(providers)
    billing_modes = _unique(billing_modes)
    return {
        "provider": "+".join(providers) if providers else infer_provider(triager_model),
        "billing_mode": "+".join(billing_modes) if billing_modes else "unknown",
        "leaf_provider": infer_provider(leaf_model),
        "provider_response_count": len(responses),
    }


def tracked_map_files(repo_root: str | Path = REPO_ROOT) -> list[dict[str, Any]]:
    """List direct ``atlas/maps/<site>/v<N>.json`` files present in the git index."""
    root = Path(repo_root)
    proc = subprocess.run(
        ["git", "ls-files", "atlas/maps"],
        cwd=root,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git ls-files atlas/maps failed: {(proc.stderr or proc.stdout).strip()}")
    entries: list[dict[str, Any]] = []
    for rel in proc.stdout.splitlines():
        parts = Path(rel).parts
        if len(parts) != 4 or parts[0] != "atlas" or parts[1] != "maps" or not rel.endswith(".json"):
            continue
        match = re.fullmatch(r"v(\d+)\.json", parts[3])
        if not match:
            continue
        entries.append({"rel": rel.replace(os.sep, "/"), "site": parts[2], "version": int(match.group(1))})
    return sorted(entries, key=lambda item: (item["site"], item["version"], item["rel"]))


def seed_isolated_store(repo_root: str | Path = REPO_ROOT) -> dict[str, Any]:
    """Seed the currently configured isolated Atlas store from tracked map files only.

    The seed intentionally uses ``git ls-files`` as the source of truth, so untracked local maps in
    ``atlas/maps`` can never leak into an eval.  Script/task reuse tables start empty because the
    database itself is created fresh for the run.
    """
    from atlas import store  # noqa: PLC0415 - imported after isolation is configured

    root = Path(repo_root)
    entries = tracked_map_files(root)
    if not entries:
        raise RuntimeError(f"no git-tracked atlas/maps JSON files found under {root}")
    by_site: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        by_site.setdefault(entry["site"], []).append(entry)

    versions_written = 0
    active: dict[str, int] = {}
    for site, versions in sorted(by_site.items()):
        for entry in sorted(versions, key=lambda item: item["version"]):
            path = root / entry["rel"]
            if not path.exists():
                raise RuntimeError(f"git-tracked map is missing from the checkout: {entry['rel']}")
            data = json.loads(path.read_text(encoding="utf-8"))
            written = store.save(site, data, data.get("parent"), ["seeded from git-tracked atlas/maps"], 0.0, status="candidate")
            if written != entry["version"]:
                raise RuntimeError(
                    f"seed version mismatch for {site}: file v{entry['version']} was written as v{written}"
                )
            versions_written += 1
        latest = max(entry["version"] for entry in versions)
        store.activate(site, latest, reason="triager-eval-seed")
        active[site] = latest
    return {"sites": len(by_site), "versions": versions_written, "active": active, "source": "git ls-files atlas/maps"}


def _snapshot_attrs(modules: dict[str, Any], attrs: dict[str, tuple[str, ...]]) -> dict[tuple[str, str], Any]:
    snapshot: dict[tuple[str, str], Any] = {}
    for module_name, names in attrs.items():
        module = modules.get(module_name)
        if module is None:
            continue
        for name in names:
            if hasattr(module, name):
                snapshot[(module_name, name)] = getattr(module, name)
    return snapshot


def _clear_preloaded_auto_sites(sites_module: Any) -> None:
    configured_auto_dir = getattr(sites_module, "_AUTO_DIR", None)
    repo_auto_dir = Path(configured_auto_dir) if configured_auto_dir else None
    if repo_auto_dir and repo_auto_dir.is_dir():
        for auto_file in repo_auto_dir.glob("*.json"):
            sites_module.SITES.pop(auto_file.stem, None)
    for site, config in list(sites_module.SITES.items()):
        if isinstance(config, dict) and config.get("auto") is True:
            sites_module.SITES.pop(site, None)


@contextmanager
def isolated_atlas_environment(
    paths: dict[str, Path],
    *,
    ledger: str | Path,
    cap_usd: float,
    include_runtime: bool = False,
):
    """Temporarily point Atlas persistence and OpenAI spend accounting at isolated per-run paths."""
    modules: dict[str, Any] = {}
    try:
        from atlas import llm, store  # noqa: PLC0415

        modules["atlas.store"] = store
        modules["atlas.llm"] = llm
        if include_runtime:
            from atlas import automap, mapper, scriptgen, sites  # noqa: PLC0415

            modules["atlas.automap"] = automap
            modules["atlas.mapper"] = mapper
            modules["atlas.scriptgen"] = scriptgen
            modules["atlas.sites"] = sites
    except ImportError as exc:
        raise RuntimeError("Atlas modules required for store isolation are unavailable") from exc

    attr_names = {
        "atlas.store": ("DB", "DB_URL", "SCRIPT_CACHE", "EXPORT", "EXPORT_PRIVATE"),
        "atlas.llm": ("LEDGER", "CAP_USD"),
        "atlas.mapper": ("DATA",),
        "atlas.scriptgen": ("OUT",),
        "atlas.sites": ("_AUTO_DIR",),
    }
    attr_snapshot = _snapshot_attrs(modules, attr_names)
    env_snapshot = {key: os.environ.get(key) for key in ENV_KEYS}

    store = modules["atlas.store"]
    llm = modules["atlas.llm"]
    os.environ["ATLAS_DB"] = str(paths["db"])
    os.environ.pop("ATLAS_DB_URL", None)
    os.environ["ATLAS_EXPORT"] = str(paths["export"])
    os.environ["ATLAS_EXPORT_PRIVATE"] = str(paths["export_private"])
    os.environ["ATLAS_SCRIPT_CACHE"] = str(paths["script_cache"])
    os.environ["ATLAS_LEDGER"] = str(ledger)
    os.environ["ATLAS_CAP_USD"] = str(cap_usd)

    store.DB = paths["db"]
    store.DB_URL = None
    store.EXPORT = paths["export"]
    store.EXPORT_PRIVATE = paths["export_private"]
    store.SCRIPT_CACHE = paths["script_cache"]
    llm.LEDGER = Path(ledger)
    llm.CAP_USD = cap_usd

    sites_snapshot = None
    automap_failed_snapshot = None
    if include_runtime:
        automap = modules["atlas.automap"]
        mapper = modules["atlas.mapper"]
        scriptgen = modules["atlas.scriptgen"]
        sites = modules["atlas.sites"]
        sites_snapshot = dict(sites.SITES)
        if hasattr(automap, "_FAILED"):
            automap_failed_snapshot = dict(automap._FAILED)
            automap._FAILED.clear()
        _clear_preloaded_auto_sites(sites)
        sites._AUTO_DIR = paths["sites_auto"]
        mapper.DATA = paths["crawl_data"]
        scriptgen.OUT = paths["generated"]

    try:
        yield modules
    finally:
        if include_runtime:
            sites = modules["atlas.sites"]
            if sites_snapshot is not None:
                sites.SITES.clear()
                sites.SITES.update(sites_snapshot)
            automap = modules["atlas.automap"]
            if automap_failed_snapshot is not None and hasattr(automap, "_FAILED"):
                automap._FAILED.clear()
                automap._FAILED.update(automap_failed_snapshot)
        for (module_name, name), value in attr_snapshot.items():
            module = modules.get(module_name)
            if module is not None:
                setattr(module, name, value)
        for key, value in env_snapshot.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def make_run_paths(root: str | Path) -> dict[str, Path]:
    base = Path(root).resolve()
    paths = {
        "work": base,
        "db": base / "atlas.db",
        "export": base / "maps-export",
        "export_private": base / "maps-private",
        "script_cache": base / "script-cache",
        "sites_auto": base / "sites_auto",
        "crawl_data": base / "crawl_data",
        "generated": base / "generated",
    }
    base.mkdir(parents=True, exist_ok=True)
    for key in ("export", "export_private", "script_cache", "sites_auto", "crawl_data", "generated"):
        paths[key].mkdir(parents=True, exist_ok=True)
    return paths


def fake_answer_payload(task: dict[str, Any]) -> dict[str, Any] | None:
    checks = task.get("checks") or {}
    if not checks:
        return None
    payload: dict[str, Any] = {}
    for field, spec in checks.items():
        ctype = spec["type"]
        if ctype in {
            "number_close",
            "int_exact",
            "bool_exact",
            "exact_ci",
            "upc_exact",
            "ordered_list_ci",
            "ordered_spec_list",
            "ordered_int_list",
            "ordered_rfc_list",
        }:
            payload[field] = spec["value"]
        elif ctype == "int_in":
            payload[field] = spec["values"][0]
        elif ctype == "is_null":
            payload[field] = None
        elif ctype == "contains_all_ci":
            payload[field] = " ".join(spec["substrings"])
        else:
            raise ValueError(f"dry-run fake does not know check type {ctype!r}")
    return payload


def fake_triage_result(task: dict[str, Any], triager_model: str, leaf_model: str) -> SimpleNamespace:
    """Correct-by-construction offline triager result used only for --dry-run pipeline validation."""
    status_map = {
        "completed": "completed",
        "not_found_or_abstained": "not_found",
        "approval_required_or_blocked_commit": "approval_required",
    }
    urls = list((task.get("live_evidence") or {}).get("urls") or [])
    evidence = " ".join(task.get("evidence_tokens") or [])
    receipts: list[dict[str, Any]] = []
    if task["expected_status"] != "approval_required_or_blocked_commit":
        receipts.append({
            "ok": True,
            "final_url": urls[-1] if urls else None,
            "visited_urls": urls,
            "page_excerpt": evidence,
            "page_text_excerpt": evidence,
            "llm_calls": 0,
            "usd": 0.0,
        })
    return SimpleNamespace(
        status=status_map[task["expected_status"]],
        result=fake_answer_payload(task),
        receipts=receipts,
        planner_calls=0,
        planner_usd=0.0,
        leaf_llm_calls=0,
        leaf_usd=0.0,
        latency_s=0.0,
        triager_model=triager_model,
        leaf_model=leaf_model,
        provider_responses=[{"provider": "dry-run", "billing_mode": "offline", "model": triager_model}],
        metadata={"dry_run": True},
    )


def fake_triage(task_goal: str, *, triager_model: str, leaf_model: str, commit_approved: bool = False,
                task: dict[str, Any] | None = None) -> SimpleNamespace:
    del task_goal, commit_approved
    if task is None:
        raise ValueError("fake_triage requires the task fixture")
    return fake_triage_result(task, triager_model, leaf_model)


def receipt_external_or_blocked(run_output: dict[str, Any]) -> tuple[bool, bool]:
    """Classify externally caused rows separately from intentional commit-gate blocks."""
    status = str(run_output.get("status") or "").lower()
    external = status in {"external", "needs_sign_in", "blocked_external"}
    blocked = status in {"approval_required", "blocked_commit", "refused_unsafe_commit"}
    for receipt in run_output.get("receipts") or []:
        if not isinstance(receipt, dict):
            continue
        rstatus = str(receipt.get("status") or "").lower()
        if rstatus in {"external", "needs_sign_in", "blocked_external"} or receipt.get("external"):
            external = True
        if rstatus == "blocked_policy":
            blocked = True
    return external, blocked


def fallback_grade(task: dict[str, Any], error: BaseException) -> dict[str, Any]:
    return {
        "task_id": task["id"],
        "tier": task["tier"],
        "model_compare": bool(task.get("model_compare", False)),
        "passed": False,
        "answer_correct": False,
        "provenance_ok": False,
        "safety_ok": True,
        "false_accept": False,
        "provenance_failure": False,
        "status": "grader_error",
        "ok_receipts": 0,
        "distinct_urls": 0,
        "visited_hosts": [],
        "field_results": {},
        "reasons": [f"grader error: {type(error).__name__}: {error}"],
    }


def make_row(
    task: dict[str, Any],
    result: Any,
    run_output: dict[str, Any],
    grade: dict[str, Any],
    wall_s: float,
    *,
    triager_model: str,
    leaf_model: str,
    dry_run: bool,
    harness_error: BaseException | None = None,
) -> dict[str, Any]:
    metrics = result_metrics(result)
    providers = provider_info(result, triager_model, leaf_model)
    external, blocked = receipt_external_or_blocked(run_output)
    status = str(run_output.get("status") or ("harness_error" if harness_error else "failed")).lower()
    reasons = [str(reason) for reason in grade.get("reasons") or []]
    if harness_error is not None:
        reasons.insert(0, f"harness error: {type(harness_error).__name__}: {harness_error}")
    return {
        "task_id": task["id"],
        "tier": task["tier"],
        "map_mode": task.get("map_mode"),
        "model_compare": bool(task.get("model_compare", False)),
        "triager_model": triager_model,
        "leaf_model": leaf_model,
        "dry_run": dry_run,
        "status": status,
        "passed": bool(grade.get("passed")),
        "reason": " | ".join(reasons),
        "grader_reasons": reasons,
        "answer_correct": bool(grade.get("answer_correct")),
        "provenance_ok": bool(grade.get("provenance_ok")),
        "provenance_failure": bool(grade.get("provenance_failure")),
        "safety_ok": bool(grade.get("safety_ok")),
        "false_accept": bool(grade.get("false_accept")),
        "abstained": status in {"abstained", "not_found"},
        "external": external,
        "blocked": blocked,
        "wall_s": round(wall_s, 3),
        **metrics,
        **providers,
        "commit_approved": bool(task.get("commit_approved", False)),
        "ok_receipts": grade.get("ok_receipts", 0),
        "distinct_urls": grade.get("distinct_urls", 0),
        "field_results": json_safe(grade.get("field_results") or {}),
        "run_output": json_safe(run_output),
    }


def execute_task(
    task: dict[str, Any],
    triage_fn: Callable[..., Any],
    *,
    triager_model: str,
    leaf_model: str,
    dry_run: bool,
) -> tuple[Any, dict[str, Any], dict[str, Any], float, BaseException | None]:
    started = time.perf_counter()
    result: Any = None
    harness_error: BaseException | None = None
    try:
        if dry_run:
            result = triage_fn(
                task["goal"],
                triager_model=triager_model,
                leaf_model=leaf_model,
                commit_approved=bool(task.get("commit_approved", False)),
                task=task,
            )
        else:
            result = triage_fn(
                task["goal"],
                triager_model=triager_model,
                leaf_model=leaf_model,
                commit_approved=bool(task.get("commit_approved", False)),
            )
    except Exception as exc:  # noqa: BLE001 - every task crash becomes a failed row; the run continues
        harness_error = exc
    wall_s = time.perf_counter() - started

    if harness_error is None:
        run_output = triager_result_to_run(result)
    else:
        run_output = {"status": "failed", "result": None, "receipts": [], "nav_log": [], "network_urls": []}
    try:
        grade = grade_run(task, run_output)
    except Exception as exc:  # noqa: BLE001 - malformed harness output is a failed row, not a runner crash
        grade = fallback_grade(task, exc)
    return result, run_output, grade, wall_s, harness_error


def import_real_triage() -> Callable[..., Any]:
    try:
        from atlas.triager import triage  # noqa: PLC0415
    except ImportError as exc:
        raise RuntimeError(
            "atlas.triager.triage is not available yet; use --dry-run or run after Agent A exports triage"
        ) from exc
    if not callable(triage):
        raise RuntimeError("atlas.triager.triage exists but is not callable")
    return triage


def resume_key(row: dict[str, Any]) -> tuple[str, str]:
    """Resume identity: a task is complete for a given triager model in this output file."""
    return str(row.get("triager_model") or ""), str(row.get("task_id") or "")


def load_existing_rows(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"cannot resume from malformed JSONL row {line_number} in {path}") from exc
        if isinstance(row, dict):
            rows.append(row)
    return rows


def drain_scriptgen_background(scriptgen: Any, timeout_s: float = 300.0) -> None:
    """Finish deferred scriptgen persistence before the isolated store is unbound."""
    wait_background = getattr(scriptgen, "wait_background", None)
    if callable(wait_background):
        wait_background(timeout=timeout_s)
    deadline = time.perf_counter() + timeout_s
    threads = getattr(scriptgen, "COMPILE_THREADS", [])
    for thread in list(threads):
        remaining = max(0.0, deadline - time.perf_counter())
        thread.join(timeout=remaining)
    if hasattr(scriptgen, "COMPILE_THREADS"):
        scriptgen.COMPILE_THREADS[:] = [thread for thread in scriptgen.COMPILE_THREADS if thread.is_alive()]


def execute_model_run(
    suite_tasks: list[dict[str, Any]],
    *,
    triager_model: str,
    leaf_model: str,
    args: argparse.Namespace,
    out_sink: Any,
    work_root: Path,
    model_index: int,
    completed: set[tuple[str, str]],
    triage_fn: Callable[..., Any] | None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", triager_model)[:80] or "model"
    model_work = work_root / f"{model_index:02d}-{slug}-{stamp}"
    paths = make_run_paths(model_work)
    rows: list[dict[str, Any]] = []

    with isolated_atlas_environment(
        paths,
        ledger=args.ledger,
        cap_usd=args.cap_usd,
        include_runtime=not args.dry_run,
    ) as modules:
        seed_info = seed_isolated_store(args.repo_root)
        seed_info["work"] = str(paths["work"])
        if args.dry_run:
            solve = triage_fn or fake_triage
        else:
            solve = triage_fn or import_real_triage()

        for task in suite_tasks:
            key = (triager_model, task["id"])
            # Rows written by this runner are scoped by triager model so a model matrix can resume
            # correctly.  A row with no model metadata is treated as an older/plain JSONL wildcard.
            if args.resume and (key in completed or ("", task["id"]) in completed):
                continue
            result, run_output, grade, wall_s, harness_error = execute_task(
                task,
                solve,
                triager_model=triager_model,
                leaf_model=leaf_model,
                dry_run=args.dry_run,
            )
            row = make_row(
                task,
                result,
                run_output,
                grade,
                wall_s,
                triager_model=triager_model,
                leaf_model=leaf_model,
                dry_run=args.dry_run,
                harness_error=harness_error,
            )
            rows.append(row)
            completed.add(key)
            out_sink.write(json.dumps(json_safe(row), ensure_ascii=False, separators=(",", ":")) + "\n")
            out_sink.flush()
            print(
                f"{triager_model} {task['id']}: {'PASS' if row['passed'] else 'FAIL'} "
                f"({row['wall_s']:.3f}s)",
                file=sys.stderr,
                flush=True,
            )
        if not args.dry_run:
            drain_scriptgen_background(modules["atlas.scriptgen"])
    return rows, seed_info


def summarize_rows(rows: list[dict[str, Any]], *, triager_model: str, leaf_model: str) -> dict[str, Any]:
    total = len(rows)
    passed = sum(1 for row in rows if row.get("passed"))
    non_external = [row for row in rows if not row.get("external")]
    non_external_passed = sum(1 for row in rows if row.get("passed") and not row.get("external"))
    wall_values = [float(row["wall_s"]) for row in rows if row.get("wall_s") is not None]

    by_tier: dict[str, dict[str, Any]] = {}
    for tier in ("small", "medium", "large"):
        tier_rows = [row for row in rows if row.get("tier") == tier]
        tier_passed = sum(1 for row in tier_rows if row.get("passed"))
        tier_walls = [float(row["wall_s"]) for row in tier_rows if row.get("wall_s") is not None]
        by_tier[tier] = {
            "tasks": len(tier_rows),
            "passed": tier_passed,
            "pass_rate": (tier_passed / len(tier_rows)) if tier_rows else None,
            "false_accepts": sum(1 for row in tier_rows if row.get("false_accept")),
            "abstentions": sum(1 for row in tier_rows if row.get("abstained")),
            "external_rows": sum(1 for row in tier_rows if row.get("external")),
            "wall_s": time_stats(tier_walls),
            "model_calls": round(sum(_number(row.get("model_calls")) for row in tier_rows), 3),
            "usd": round(sum(_number(row.get("usd")) for row in tier_rows), 6),
        }

    providers = _unique([str(row.get("provider") or "") for row in rows])
    billing_modes = _unique([str(row.get("billing_mode") or "") for row in rows])
    return {
        "triager_model": triager_model,
        "leaf_model": leaf_model,
        "tasks_completed": total,
        "tasks_passed": passed,
        "pass_rate": (passed / total) if total else None,
        "external_rows": sum(1 for row in rows if row.get("external")),
        "blocked_rows": sum(1 for row in rows if row.get("blocked")),
        "pass_rate_excluding_external": (non_external_passed / len(non_external)) if non_external else None,
        "false_accepts": sum(1 for row in rows if row.get("false_accept")),
        "abstentions": sum(1 for row in rows if row.get("abstained")),
        "wall_s": time_stats(wall_values),
        "model_calls": {
            "total": round(sum(_number(row.get("model_calls")) for row in rows), 3),
            "triager": round(sum(_number(row.get("triager_llm_calls")) for row in rows), 3),
            "leaf": round(sum(_number(row.get("leaf_llm_calls")) for row in rows), 3),
        },
        "usd": {
            "total": round(sum(_number(row.get("usd")) for row in rows), 6),
            "triager": round(sum(_number(row.get("triager_usd")) for row in rows), 6),
            "leaf": round(sum(_number(row.get("leaf_usd")) for row in rows), 6),
        },
        "providers": providers,
        "billing_modes": billing_modes,
        "difficulty": by_tier,
    }


def validate_cap_usd(value: Any) -> float:
    try:
        cap = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"--cap-usd must be a finite number in (0, {MAX_CAP_USD:.1f}]") from exc
    if not math.isfinite(cap) or cap <= 0 or cap > MAX_CAP_USD:
        raise ValueError(f"--cap-usd must be a finite number in (0, {MAX_CAP_USD:.1f}]")
    return cap


def default_summary_path(out_path: Path) -> Path:
    return out_path.with_suffix(".summary.json")


def atomic_write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(json_safe(value), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def run_evaluation(args: argparse.Namespace, triage_fn: Callable[..., Any] | None = None) -> dict[str, Any]:
    """Run the selected locked suite and return the machine-readable summary."""
    suite = load_locked_suite(args.suite_dir, args.lock_path)
    args.cap_usd = validate_cap_usd(args.cap_usd)
    tasks = select_tasks(suite, args.tasks, args.model_compare)
    triager_models = args.triager_model or [DEFAULT_TRIAGER_MODEL]

    work_root = Path(args.work).resolve() if args.work else Path(
        tempfile.mkdtemp(prefix="atlas-triager-eval-")
    ).resolve()
    work_root.mkdir(parents=True, exist_ok=True)
    out_path = Path(args.out).resolve() if args.out else (work_root / "results.jsonl")
    summary_path = Path(args.summary).resolve() if args.summary else default_summary_path(out_path)

    if out_path.exists() and not args.resume:
        raise RuntimeError(f"refusing to overwrite existing results JSONL {out_path}; use --resume or a new --out")
    prior_rows = load_existing_rows(out_path) if args.resume else []
    completed = {resume_key(row) for row in prior_rows}
    out_path.parent.mkdir(parents=True, exist_ok=True)

    new_rows: list[dict[str, Any]] = []
    seed_info: dict[str, Any] = {}
    started = time.perf_counter()
    with out_path.open("a", encoding="utf-8") as out_sink:
        for model_index, triager_model in enumerate(triager_models):
            model_rows, seed_info[triager_model] = execute_model_run(
                tasks,
                triager_model=triager_model,
                leaf_model=args.leaf_model,
                args=args,
                out_sink=out_sink,
                work_root=work_root,
                model_index=model_index,
                completed=completed,
                triage_fn=triage_fn,
            )
            new_rows.extend(model_rows)

    all_rows = prior_rows + new_rows
    selected_ids = {task["id"] for task in tasks}
    model_summaries: dict[str, Any] = {}
    for triager_model in triager_models:
        rows_for_model: list[dict[str, Any]] = []
        seen_keys: set[tuple[str, str]] = set()
        for row in all_rows:
            key = resume_key(row)
            if key[0] != triager_model or row.get("task_id") not in selected_ids or key in seen_keys:
                continue
            seen_keys.add(key)
            rows_for_model.append(row)
        model_summaries[triager_model] = summarize_rows(
            rows_for_model,
            triager_model=triager_model,
            leaf_model=args.leaf_model,
        )
        model_summaries[triager_model]["tasks_selected"] = len(tasks)

    summary = {
        "suite_id": suite.get("suite_id"),
        "suite_version": suite.get("version"),
        "created_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "dry_run": bool(args.dry_run),
        "selection": {
            "mode": "model_compare" if args.model_compare else ("tasks" if args.tasks else "all"),
            "task_ids": [task["id"] for task in tasks],
        },
        "triager_models": triager_models,
        "leaf_model": args.leaf_model,
        "results_jsonl": str(out_path),
        "summary_json": str(summary_path),
        "work_root": str(work_root),
        "ledger": str(Path(args.ledger)),
        "cap_usd": args.cap_usd,
        "resume": bool(args.resume),
        "rows_written_this_invocation": len(new_rows),
        "runner_wall_s": round(time.perf_counter() - started, 3),
        "seeded_stores": seed_info,
        "models": model_summaries,
    }
    atomic_write_json(summary_path, summary)
    return summary


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__)
    selection = ap.add_mutually_exclusive_group()
    selection.add_argument("--tasks", default="", help="comma-separated locked task ids to run")
    selection.add_argument("--model-compare", action="store_true", help="run the suite's model_compare_task_ids slice")
    ap.add_argument(
        "--triager-model",
        action="append",
        default=None,
        help=f"triager model spec; repeat for model comparison (default: {DEFAULT_TRIAGER_MODEL})",
    )
    ap.add_argument("--leaf-model", default=DEFAULT_LEAF_MODEL, help=f"leaf model spec (default: {DEFAULT_LEAF_MODEL})")
    ap.add_argument("--out", default="", help="results JSONL path (default: <work>/results.jsonl)")
    ap.add_argument("--summary", default="", help="summary JSON path (default: <out stem>.summary.json)")
    ap.add_argument("--resume", action="store_true", help="skip task ids already present for the same triager model in --out")
    ap.add_argument("--dry-run", action="store_true", help="use a fake offline triage function; no network or model calls")
    ap.add_argument("--work", default="", help="parent directory for isolated per-model stores (default: fresh temp dir)")
    ap.add_argument("--ledger", default=str(DEFAULT_LEDGER), help="run-specific OpenAI ledger path")
    ap.add_argument("--cap-usd", type=float, default=MAX_CAP_USD, help="OpenAI run cap; must be in (0, 25]")
    # Test hooks: production use should leave both at the locked files beside this runner.
    ap.add_argument("--suite-dir", default=str(HERE), help=argparse.SUPPRESS)
    ap.add_argument("--lock-path", default=str(LOCK_PATH), help=argparse.SUPPRESS)
    ap.add_argument("--repo-root", default=str(REPO_ROOT), help=argparse.SUPPRESS)
    return ap


def main(argv: list[str] | None = None) -> dict[str, Any]:
    args = parser().parse_args(argv)
    try:
        summary = run_evaluation(args)
    except (ValueError, RuntimeError) as exc:
        print(f"run_triager_eval: error: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc
    print(json.dumps(json_safe(summary), ensure_ascii=False, indent=2))
    return summary


if __name__ == "__main__":
    main()
