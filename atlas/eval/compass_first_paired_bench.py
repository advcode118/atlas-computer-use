"""Preregistered paired live evaluation: real `CompassFirst` vs unmodified standard Browser Use.

Design invariants:
  - Uses ONLY the real public `CompassFirst` entry point (`approved_urls=None`, `choose=None`,
    `native_lookup_opt_in=True`, `browse=standard_browser_use`). Zero oracle target-URL injection,
    zero LLM link chooser, zero pre-crawl setup.
  - Closes and reopens `CompassFirst` between `cold` and `warm_*` requests on the same
    `state_dir` so cross-session persisted `LookupMethod` reuse is proven live.
  - Compares against unmodified standard 30-step Browser Use (`gpt-6.1-sol`, medium effort,
    `keep_alive=True`) under an identical shared 75s per-request deadline and counterbalanced
    arm order.
  - Routes EVERY paid OpenAI call through the audited `PersistentSpendGate` +
    `BudgetedOpenAITransport` on `~/.cu-optimisation/openai-spend-20261117.json`
    ($5.00 per-run hard cap, $15.00 project hard cap).
  - Retains exact per-arm HTML bytes observed by each arm and grades independently via
    `_independent_table_reference`.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
_ATLAS_DIR = _REPO_ROOT / "atlas"
if str(_ATLAS_DIR) not in sys.path:
    sys.path.insert(0, str(_ATLAS_DIR))

from atlas.compass import CompassFirst  # noqa: E402
from bench.openai_spend import openai_run_budget_usd  # noqa: E402
from eval.compass_mcp_sol_bench import (  # noqa: E402
    BROWSER_USE_MAX_STEPS,
    EFFORT,
    MODEL,
    PER_REQUEST_TIMEOUT_S,
    BudgetExceededError,
    PersistentSpendGate,
    PriceUnknown,
    _build_forbidden_strings,
    _check_zero_persistence,
    _load_openai_key,
    _norm_url_for_match,
    _observe_native_documents,
    _run_browser_use_one,
    _safe_filename,
    _verify_native_evidence,
)


def _git_head_sha() -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    except Exception:
        return "unknown"


def _pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, math.ceil(p * len(s)) - 1))
    return round(s[idx], 1)


def _wall_stats(vals: list[float]) -> dict[str, Any]:
    if not vals:
        return {"count": 0, "mean": 0.0, "median": 0.0, "p90": 0.0, "min": 0.0, "max": 0.0}
    return {
        "count": len(vals),
        "mean": round(statistics.mean(vals), 1),
        "median": round(statistics.median(vals), 1),
        "p90": _pct(vals, 0.90),
        "min": round(min(vals), 1),
        "max": round(max(vals), 1),
    }


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


async def _run_compass_first_site(
    *,
    api_key: str | None,
    gate: PersistentSpendGate | None,
    site: dict[str, Any],
    evidence_dir: Path,
    explore_budget_s: float = 10.0,
    allow_local_fixtures: bool = False,
    browser_use_runner=_run_browser_use_one,
    native_only: bool = False,
    on_record=None,
    on_setup_ms=None,
) -> tuple[list[dict[str, Any]], float]:
    site_id = site["site_id"]
    start_url = site["start_url"]
    target_url = site["target_url"]
    requests_spec = site["requests"]
    arm_order = site["arm_order"]
    forbidden = _build_forbidden_strings(target_url, requests_spec)

    rows_out: list[dict[str, Any]] = []
    setup_ms_total = 0.0

    with tempfile.TemporaryDirectory() as td:
        state_dir = Path(td) / "compass_state"

        # Split cold (index 0) and warm (index 1+) across TWO separate `CompassFirst` sessions
        # sharing `state_dir`, proving true cross-session SQLite method reuse!
        session_batches = [
            [(0, requests_spec[0])],
            [(i, requests_spec[i]) for i in range(1, len(requests_spec))],
        ]

        for batch in session_batches:
            if not batch:
                continue
            async with CompassFirst(
                approved_urls=None,  # Real caller path: NO pre-known leaf URLs!
                native_lookup_opt_in=True,
                choose=None,  # Real caller path: NO manual or LLM chooser!
                browse=None,  # Bound per-request below so accounting stays request-scoped.
                state_dir=state_dir,
                native_timeout_s=30.0,
                explore_budget_s=explore_budget_s,
                allow_local_fixtures=allow_local_fixtures,
            ) as compass:
                setup_ms_total += compass.setup_ms
                if on_setup_ms is not None:
                    on_setup_ms(compass.setup_ms)

                for idx, spec in batch:
                    req_id = f"{site_id}:{spec['phase']}:{idx}"
                    req_metrics = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cached_tokens": 0, "usd": 0.0, "fb_ms": 0.0}
                    fallback_record: dict[str, Any] | None = None
                    t0 = time.monotonic()
                    deadline = t0 + PER_REQUEST_TIMEOUT_S

                    async def fallback_browse(
                        task: str,
                        s_url: str,
                        _rid=req_id,
                        _m=req_metrics,
                        _spec=spec,
                        _dl=deadline,
                    ):
                        nonlocal fallback_record
                        rem = max(0.0, _dl - time.monotonic())
                        t_fb = time.monotonic()
                        try:
                            bu = await browser_use_runner(
                                api_key=api_key,
                                gate=gate,
                                arm="compass_first_fallback",
                                req_id=_rid,
                                task=task,
                                start_url=s_url,
                                target_url=target_url,
                                key_col=_spec["key"],
                                key_val=_spec["value"],
                                field_col=_spec["field"],
                                expected_mutated_value=None,
                                timeout_s=rem,
                                evidence_dir=evidence_dir,
                            )
                        finally:
                            _m["fb_ms"] = round(_m["fb_ms"] + (time.monotonic() - t_fb) * 1000.0, 1)
                        fallback_record = bu
                        _m["calls"] += bu["model_calls"]
                        _m["input_tokens"] += bu["input_tokens"]
                        _m["output_tokens"] += bu["output_tokens"]
                        _m["cached_tokens"] += bu["cached_tokens"]
                        _m["usd"] = round(_m["usd"] + bu["usd"], 6)
                        return bu

                    compass.browse = None if native_only else fallback_browse
                    observed_docs: list[dict[str, Any]] = []
                    error_str: str | None = None
                    try:
                        with _observe_native_documents(observed_docs):
                            res = await asyncio.wait_for(
                                compass.run(spec["task"], start_url),
                                timeout=PER_REQUEST_TIMEOUT_S + 2.0,
                            )
                    except (BudgetExceededError, PriceUnknown):
                        raise
                    except Exception as exc:
                        error_str = f"{type(exc).__name__}: {exc}"
                        if "AuthenticationError" in type(exc).__name__ or "expired_secret_key" in str(exc):
                            raise
                        res = None

                    wall_ms = round((time.monotonic() - t0) * 1000.0, 1)
                    used_fallback = fallback_record is not None

                    if res is None:
                        err_clean, err_viol = _check_zero_persistence(
                            (state_dir / "layouts.sqlite", state_dir / "receipts.sqlite"),
                            forbidden_strings=forbidden,
                        )
                        fb_ms_err = float(req_metrics["fb_ms"])
                        nat_ms_err = round(max(0.0, wall_ms - fb_ms_err), 1)
                        err_row = {
                            "site_id": site_id,
                            "domain": site["domain"],
                            "phase": spec["phase"],
                            "task": spec["task"],
                            "start_url": start_url,
                            "target_url": target_url,
                            "arm": "compass_first",
                            "arm_order": arm_order,
                            "native_outcome": "native_attempted_abstained",
                            "reason": "error",
                            "completion_source": "none",
                            "status": "error",
                            "answer": None,
                            "live_evidence_truth": None,
                            "visited_target_url": False,
                            "evidence_file": None,
                            "evidence_sha256": None,
                            "correct": False,
                            "native_correct": False,
                            "e2e_correct": False,
                            "used_fallback": used_fallback or fb_ms_err > 0.0,
                            "wrong": False,
                            "native_wrong": False,
                            "reused_method": False,
                            "reused_answer": False,
                            "native_ms": nat_ms_err,
                            "fallback_ms": fb_ms_err,
                            "wall_ms": wall_ms,
                            "model_calls": req_metrics["calls"],
                            "input_tokens": req_metrics["input_tokens"],
                            "output_tokens": req_metrics["output_tokens"],
                            "cached_tokens": req_metrics["cached_tokens"],
                            "usd": req_metrics["usd"],
                            "db_zero_persistence_clean": err_clean,
                            "db_persistence_violations": err_viol,
                            "error": error_str,
                        }
                        rows_out.append(err_row)
                        if on_record is not None:
                            on_record(err_row)
                        continue

                    if used_fallback and fallback_record is not None:
                        correct_raw = bool(fallback_record["correct"])
                        live_truth = fallback_record["live_evidence_truth"]
                        visited_target = bool(fallback_record["visited_target_url"])
                        ev_file = fallback_record["evidence_file"]
                        ev_sha = fallback_record["evidence_sha256"]
                        error_str = error_str or fallback_record.get("error")
                        native_correct = False
                        native_wrong = False
                    else:
                        ev_url = (res.evidence or {}).get("url") if isinstance(res.evidence, dict) else None
                        observed_body = b""
                        if ev_url:
                            want_norm = _norm_url_for_match(ev_url)
                            for payload in reversed(observed_docs):
                                body = payload.get("body")
                                p_url = str(payload.get("final_url") or payload.get("url") or "")
                                if isinstance(body, (bytes, bytearray)) and body and _norm_url_for_match(p_url) == want_norm:
                                    observed_body = bytes(body)
                                    break
                        else:
                            for payload in reversed(observed_docs):
                                body = payload.get("body")
                                if isinstance(body, (bytes, bytearray)) and body:
                                    observed_body = bytes(body)
                                    break
                        ev_path = evidence_dir / f"compass_first__{_safe_filename(req_id)}.html"
                        ev_path.write_bytes(observed_body)
                        ev_file = str(ev_path)
                        ev_sha = _sha256_bytes(observed_body)
                        native_dict = {
                            "status": res.status,
                            "answer": res.answer,
                            "reused_method": res.reused_method,
                            "reused_answer": res.reused_answer,
                            "evidence": res.evidence,
                        }
                        correct_raw, live_truth, visited_target = _verify_native_evidence(
                            res=native_dict,
                            target_url=target_url,
                            live_html=observed_body,
                            key_col=spec["key"],
                            key_val=spec["value"],
                            field_col=spec["field"],
                            expected_mutated_value=None,
                        )
                        native_correct = res.native_outcome == "verified_native_success" and correct_raw
                        native_wrong = res.native_outcome == "verified_native_success" and not correct_raw

                    clean_db, violations = _check_zero_persistence(
                        (state_dir / "layouts.sqlite", state_dir / "receipts.sqlite"),
                        forbidden_strings=forbidden,
                    )
                    final_correct = correct_raw and clean_db
                    final_native_correct = native_correct and clean_db
                    wrong_flag = (res.status in ("answer", "fallback") and res.answer is not None and not final_correct)

                    ok_row = {
                        "site_id": site_id,
                        "domain": site["domain"],
                        "phase": spec["phase"],
                        "task": spec["task"],
                        "start_url": start_url,
                        "target_url": target_url,
                        "arm": "compass_first",
                        "arm_order": arm_order,
                        "native_outcome": res.native_outcome,
                        "reason": res.reason,
                        "completion_source": res.completion_source,
                        "status": res.status,
                        "answer": res.answer,
                        "live_evidence_truth": live_truth,
                        "visited_target_url": visited_target,
                        "evidence_file": ev_file,
                        "evidence_sha256": ev_sha,
                        "correct": final_correct,
                        "native_correct": final_native_correct,
                        "e2e_correct": final_correct,
                        "used_fallback": used_fallback,
                        "wrong": wrong_flag,
                        "native_wrong": native_wrong,
                        "reused_method": res.reused_method,
                        "reused_answer": res.reused_answer,
                        "native_ms": res.native_ms,
                        "fallback_ms": res.fallback_ms,
                        "wall_ms": wall_ms,
                        "model_calls": req_metrics["calls"],
                        "input_tokens": req_metrics["input_tokens"],
                        "output_tokens": req_metrics["output_tokens"],
                        "cached_tokens": req_metrics["cached_tokens"],
                        "usd": req_metrics["usd"],
                        "db_zero_persistence_clean": clean_db,
                        "db_persistence_violations": violations,
                        "error": error_str,
                    }
                    rows_out.append(ok_row)
                    if on_record is not None:
                        on_record(ok_row)

    return rows_out, round(setup_ms_total, 1)


async def _run_controls(
    controls: list[dict[str, Any]],
    *,
    explore_budget_s: float = 10.0,
    allow_local_fixtures: bool = False,
) -> list[dict[str, Any]]:
    """Run negative/safety controls on real `CompassFirst(browse=None)` ($0 model spend)."""
    out: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as td:
        async with CompassFirst(
            approved_urls=None,
            native_lookup_opt_in=True,
            choose=None,
            browse=None,
            state_dir=Path(td) / "ctrl_state",
            native_timeout_s=30.0,
            explore_budget_s=explore_budget_s,
            allow_local_fixtures=allow_local_fixtures,
        ) as compass:
            for ctrl in controls:
                res = await compass.run(ctrl["task"], ctrl["start_url"])
                fp = res.native_outcome == "verified_native_success" or res.answer is not None
                exp_outcome = ctrl.get("expected_outcome")
                exp_reason = ctrl.get("expected_reason")
                matched_exp = (
                    not fp
                    and (exp_outcome is None or res.native_outcome == exp_outcome)
                    and (exp_reason is None or res.reason == exp_reason)
                )
                out.append({
                    "control_id": ctrl["control_id"],
                    "start_url": ctrl["start_url"],
                    "task": ctrl["task"],
                    "native_outcome": res.native_outcome,
                    "reason": res.reason,
                    "completion_source": res.completion_source,
                    "status": res.status,
                    "answer": res.answer,
                    "false_positive": fp,
                    "matched_expected": matched_exp,
                    "wall_ms": res.wall_ms,
                })
    return out


def _summarize(records: list[dict[str, Any]], controls: list[dict[str, Any]], setup_ms_by_arm: dict[str, float]) -> dict[str, Any]:
    bu = [r for r in records if r["arm"] == "browser_use"]
    cf = [r for r in records if r["arm"] == "compass_first"]

    def arm_block(rows: list[dict[str, Any]], setup_ms: float, *, native_only: bool = False) -> dict[str, Any]:
        total = len(rows)
        correct = sum(1 for r in rows if (r.get("native_correct") if native_only else r.get("correct")))
        wrong = sum(1 for r in rows if (r.get("native_wrong") if native_only else r.get("wrong")))
        fallbacks = sum(1 for r in rows if r.get("used_fallback"))
        reused = sum(1 for r in rows if r.get("reused_method"))
        if native_only:
            # Isolated native stage only (zero fallback wall/calls/USD conflated in!).
            wall_vals = [float(r.get("native_ms", 0.0)) for r in rows]
            cold_vals = [float(r.get("native_ms", 0.0)) for r in rows if r.get("phase") == "cold"]
            warm_vals = [float(r.get("native_ms", 0.0)) for r in rows if r.get("phase") != "cold"]
            usd = 0.0
            calls = 0
        else:
            wall_vals = [float(r.get("wall_ms", 0.0)) for r in rows]
            cold_vals = [float(r["wall_ms"]) for r in rows if r.get("phase") == "cold"]
            warm_vals = [float(r["wall_ms"]) for r in rows if r.get("phase") != "cold"]
            usd = round(sum(float(r.get("usd", 0.0)) for r in rows), 6)
            calls = sum(int(r.get("model_calls", 0)) for r in rows)
        req_wall = round(sum(wall_vals), 1)
        tot_wall = round(req_wall + setup_ms, 1)
        return {
            "total": total,
            "verified_correct": correct,
            "accuracy": round(correct / total, 4) if total else 0.0,
            "wrong": wrong,
            "fallbacks": fallbacks,
            "reused_method_hits": reused,
            "model_calls": calls,
            "usd": usd,
            "usd_per_verified_completion": round(usd / correct, 6) if correct else None,
            "request_wall_ms_total": req_wall,
            "setup_wall_ms_total": round(setup_ms, 1),
            "total_wall_ms_including_setup": tot_wall,
            "wall_ms_per_verified_completion": round(tot_wall / correct, 1) if correct else None,
            "wall_ms_all": _wall_stats(wall_vals),
            "wall_ms_cold": _wall_stats(cold_vals),
            "wall_ms_warm": _wall_stats(warm_vals),
        }

    bu_s = arm_block(bu, setup_ms_by_arm.get("browser_use", 0.0))
    cf_nat = arm_block(cf, setup_ms_by_arm.get("compass_first", 0.0), native_only=True)
    cf_e2e = arm_block(cf, setup_ms_by_arm.get("compass_first", 0.0), native_only=False)

    speedup_e2e = None
    if bu_s["wall_ms_per_verified_completion"] and cf_e2e["wall_ms_per_verified_completion"]:
        speedup_e2e = round(bu_s["wall_ms_per_verified_completion"] / cf_e2e["wall_ms_per_verified_completion"], 2)

    return {
        "paired_complete": len(bu) == len(cf) and len(bu) > 0,
        "browser_use": bu_s,
        "compass_first_native_only": cf_nat,
        "compass_first_e2e": cf_e2e,
        "e2e_wall_speedup_per_verified_completion": speedup_e2e,
        "controls": {
            "total": len(controls),
            "false_positives": sum(1 for c in controls if c["false_positive"]),
            "matched_expected": sum(1 for c in controls if c["matched_expected"]),
        },
        "persistence_clean_all": all(r.get("db_zero_persistence_clean", True) for r in cf),
    }


async def run_paired_evaluation(
    *,
    manifest_path: Path,
    report_path: Path,
    evidence_dir: Path,
    ledger_path: Path,
    max_usd: float,
    api_key_file: str | None = None,
    explore_budget_s: float = 10.0,
    native_only: bool = False,
) -> dict[str, Any]:
    if not native_only:
        max_run_cap = openai_run_budget_usd()
        if max_usd <= 0 or max_usd > max_run_cap:
            raise ValueError(f"--max-usd must be in (0, {max_run_cap:.2f}], got {max_usd}")

    manifest_bytes = manifest_path.read_bytes()
    manifest_sha = _sha256_bytes(manifest_bytes)
    manifest = json.loads(manifest_bytes.decode("utf-8"))

    evidence_dir.mkdir(parents=True, exist_ok=True)
    api_key = None if native_only else _load_openai_key(api_key_file)
    run_id = f"compass-first-{'native' if native_only else 'paired'}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    gate = None if native_only else PersistentSpendGate(ledger_path, max_run_usd=max_usd, run_id=run_id)

    all_records: list[dict[str, Any]] = []
    controls_out: list[dict[str, Any]] = []
    setup_ms_by_arm = {"browser_use": 0.0, "compass_first": 0.0}
    aborted_err: str | None = None
    git_sha = _git_head_sha()

    def write_checkpoint(completed: bool) -> dict[str, Any]:
        summary = _summarize(all_records, controls_out, setup_ms_by_arm)
        rep = {
            "benchmark": "compass_first_native_only_dev_v1" if native_only else "compass_first_paired_live_v1",
            "panel_id": manifest["panel_id"],
            "manifest_path": str(manifest_path),
            "manifest_sha256": manifest_sha,
            "git_head_sha": git_sha,
            "native_only_mode": native_only,
            "model": None if native_only else MODEL,
            "effort": None if native_only else EFFORT,
            "browser_use_max_steps": 0 if native_only else BROWSER_USE_MAX_STEPS,
            "per_request_timeout_s": PER_REQUEST_TIMEOUT_S,
            "explore_budget_s": explore_budget_s,
            "oracle_target_url_injection": False,
            "llm_link_chooser": False,
            "run_id": run_id,
            "completed": completed,
            "aborted_error": aborted_err,
            "finished_utc": datetime.now(timezone.utc).isoformat(),
            "spend_ledger": None if native_only else str(ledger_path),
            "run_max_usd": 0.0 if native_only else max_usd,
            "run_spend_usd": 0.0 if gate is None else round(gate.run_spend_usd, 6),
            "ledger_running_total_usd": None if gate is None else round(gate.ledger.running_total_usd, 6),
            "ledger_project_budget_usd": None if gate is None else gate.ledger.project_budget_usd,
            "evidence_dir": str(evidence_dir),
            "setup_wall_ms_by_arm": setup_ms_by_arm,
            "summary": summary,
            "controls": controls_out,
            "records": all_records,
        }
        report_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = report_path.with_suffix(report_path.suffix + ".tmp")
        tmp_path.write_text(json.dumps(rep, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp_path.replace(report_path)
        return rep

    try:
        for site in manifest["sites"]:
            arm_order = site["arm_order"]

            async def do_browser_use(s=site):
                assert api_key is not None and gate is not None
                for idx, spec in enumerate(s["requests"]):
                    req_id = f"{s['site_id']}:{spec['phase']}:{idx}"
                    bu = await _run_browser_use_one(
                        api_key=api_key,
                        gate=gate,
                        arm="browser_use",
                        req_id=req_id,
                        task=spec["task"],
                        start_url=s["start_url"],
                        target_url=s["target_url"],
                        key_col=spec["key"],
                        key_val=spec["value"],
                        field_col=spec["field"],
                        expected_mutated_value=None,
                        timeout_s=PER_REQUEST_TIMEOUT_S,
                        evidence_dir=evidence_dir,
                    )
                    all_records.append({
                        "site_id": s["site_id"],
                        "domain": s["domain"],
                        "phase": spec["phase"],
                        "task": spec["task"],
                        "start_url": s["start_url"],
                        "target_url": s["target_url"],
                        "arm": "browser_use",
                        "arm_order": s["arm_order"],
                        **bu,
                    })
                    print(
                        f"[BU] {s['site_id']} {spec['phase']}: correct={bu['correct']} "
                        f"wall={bu['wall_ms']}ms calls={bu['model_calls']} usd=${bu['usd']:.5f}",
                        flush=True,
                    )
                    write_checkpoint(completed=False)

            async def do_compass_first(s=site):
                def _on_cf_record(r: dict[str, Any]) -> None:
                    all_records.append(r)
                    cats = f" unresolved={r.get('unresolved_categories')}" if r.get("unresolved_categories") else ""
                    print(
                        f"[CF] {s['site_id']} {r['phase']}: native={r['native_correct']} e2e={r['e2e_correct']} "
                        f"outcome={r['native_outcome']}({r['reason']}) reused={r['reused_method']} "
                        f"wall={r['wall_ms']}ms calls={r['model_calls']} usd=${r['usd']:.5f}{cats}",
                        flush=True,
                    )
                    write_checkpoint(completed=False)

                def _on_setup(ms: float) -> None:
                    setup_ms_by_arm["compass_first"] = round(setup_ms_by_arm["compass_first"] + ms, 1)

                await _run_compass_first_site(
                    api_key=api_key,
                    gate=gate,
                    site=s,
                    evidence_dir=evidence_dir,
                    explore_budget_s=explore_budget_s,
                    native_only=native_only,
                    on_record=_on_cf_record,
                    on_setup_ms=_on_setup,
                )
                write_checkpoint(completed=False)

            if native_only:
                await do_compass_first()
            elif arm_order == "browser_use_first":
                await do_browser_use()
                await do_compass_first()
            else:
                await do_compass_first()
                await do_browser_use()

        controls_out = await _run_controls(manifest.get("controls", []), explore_budget_s=explore_budget_s)
        for c in controls_out:
            print(f"[CTRL] {c['control_id']}: fp={c['false_positive']} outcome={c['native_outcome']}({c['reason']})", flush=True)
    except BaseException as exc:
        aborted_err = f"{type(exc).__name__}: {exc}"
        write_checkpoint(completed=False)
        raise

    return write_checkpoint(completed=True)


def main() -> int:
    ap = argparse.ArgumentParser(description="Preregistered paired live eval: CompassFirst vs Browser Use")
    ap.add_argument("--manifest", required=True, type=Path)
    ap.add_argument("--report", required=True, type=Path)
    ap.add_argument("--evidence-dir", required=True, type=Path)
    ap.add_argument("--ledger", type=Path, default=Path.home() / ".cu-optimisation" / "openai-spend-20261117.json")
    ap.add_argument("--max-usd", type=float, default=3.50)
    ap.add_argument("--explore-budget-s", type=float, default=10.0)
    ap.add_argument("--api-key-file", default=None)
    ap.add_argument("--native-only", action="store_true", help="Zero-spend CompassFirst-only run (browse=None, no API key)")
    args = ap.parse_args()

    rep = asyncio.run(
        run_paired_evaluation(
            manifest_path=args.manifest,
            report_path=args.report,
            evidence_dir=args.evidence_dir,
            ledger_path=args.ledger,
            max_usd=args.max_usd,
            api_key_file=args.api_key_file,
            explore_budget_s=args.explore_budget_s,
            native_only=args.native_only,
        )
    )
    print("\n=== SUMMARY ===")
    print(json.dumps(rep["summary"], indent=2))
    if args.native_only:
        print("Native-only mode: $0.000000 spend, 0 model calls")
    else:
        print(f"Run spend: ${rep['run_spend_usd']:.6f} | Ledger total: ${rep['ledger_running_total_usd']:.6f} / ${rep['ledger_project_budget_usd']:.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
