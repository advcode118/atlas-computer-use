"""Measure static-first leaf sufficiency on recorded Compass traces.

Offline except for plain public GETs of the leaf start URLs (robots.txt included). No model calls.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atlas import compiled, contract, rt as rt_impl, scriptgen, static_first  # noqa: E402


def _leaf_rows(path: Path) -> list[dict]:
    rows = []
    with path.open(encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, 1):
            row = json.loads(line)
            if row.get("row_type") or not isinstance(row.get("run_output"), dict):
                continue
            for trace_index, trace in enumerate(row.get("run_output", {}).get("traces") or []):
                action = trace.get("action") if isinstance(trace.get("action"), dict) else {}
                receipt = trace.get("receipt") if isinstance(trace.get("receipt"), dict) else {}
                if trace.get("action_type") != "run_step" or not action.get("start_url"):
                    continue
                rows.append({"task_id": row.get("task_id"), "pass_index": row.get("pass_index"),
                             "trace_index": trace_index, "leaf_id": action.get("id") or receipt.get("task_id"),
                             "action": action, "receipt": receipt,
                             "leaf_latency_s": float(trace.get("latency_s") or receipt.get("latency_s") or 0.0),
                             "line_no": line_no})
    return rows


def _spec_from_action(action: dict) -> contract.StepSpec:
    task = {"task": action.get("task") or "", "site": action.get("site"), "start_url": action.get("start_url"),
            "id": action.get("id") or "", "task_kind": action.get("task_kind") or "extract_value",
            "effect_class": action.get("effect_class") or "read_only",
            "output_schema": action.get("output_schema"), "postcondition": action.get("postcondition"),
            "auth_state": action.get("auth_state"), "answer_format": action.get("answer_format"),
            "allowed_hosts": action.get("allowed_hosts"), "operator_allowed_hosts": action.get("operator_allowed_hosts")}
    session = action.get("session") or action.get("session_id")
    if session:
        task["session_id"] = session if isinstance(session, str) else json.dumps(session, sort_keys=True)
    return contract.StepSpec.from_task(task)


def _fetch_one(url: str, spec: contract.StepSpec) -> dict:
    cfg = static_first.config_for(spec, site=spec.site, timeout=8.0)
    if cfg is None:
        return {"ok": False, "reason": "step not eligible", "fetch_s": 0.0}
    started = time.perf_counter()
    try:
        fetch = rt_impl.static_fetch_resolve(url, cfg)
        return {"ok": True, "fetch": fetch, "fetch_s": time.perf_counter() - started, "config": cfg}
    except Exception as e:  # noqa: BLE001 - measurement records the same conservative fallback reason
        return {"ok": False, "reason": str(e)[:240], "fetch_s": time.perf_counter() - started, "config": cfg}


def _pre_coercion_answer(answer, schema):
    """Recorded receipts are post-schema coercion; scripts grounded their display strings before that coercion."""
    import copy
    out = copy.deepcopy(answer)
    types = contract.schema_field_types(schema)
    numeric = {"integer", "number"}

    def convert(row):
        if not isinstance(row, dict):
            return
        for key, value in row.items():
            if types.get(key) in numeric and isinstance(value, (int, float)) and not isinstance(value, bool):
                row[key] = str(value)

    if isinstance(out, list):
        for row in out:
            convert(row)
    elif isinstance(out, dict):
        convert(out)
    elif isinstance(out, (int, float)) and not isinstance(out, bool):
        scalar_types = contract._output_schema_scalar_types(schema)
        if scalar_types and scalar_types[0] in numeric:
            out = str(out)
    return out


def _visible_text(html: str) -> str:
    try:
        return compiled.page_text(compiled.parse(html))
    except Exception:  # noqa: BLE001
        return ""


def _measure_leaf(leaf: dict, fetched: dict) -> dict:
    action = leaf["action"]
    receipt = leaf["receipt"]
    spec = _spec_from_action(action)
    raw_contract = receipt.get("raw_contract") if isinstance(receipt.get("raw_contract"), dict) else {}
    timing = raw_contract.get("timing_s") if isinstance(raw_contract.get("timing_s"), dict) else {}
    try:
        browser_run_s = float(timing.get("browser_run") or timing.get("exec") or 0.0)
    except (TypeError, ValueError):
        browser_run_s = 0.0
    out = {"task_id": leaf["task_id"], "pass_index": leaf["pass_index"], "leaf_id": leaf["leaf_id"],
           "start_url": action.get("start_url"), "leaf_latency_s": leaf["leaf_latency_s"],
           "browser_run_s": browser_run_s,
           "leaf_status": receipt.get("status"), "leaf_verified": bool(receipt.get("verified")),
           "fetch_s": fetched.get("fetch_s") or 0.0}
    if not fetched.get("ok"):
        out.update(preflight_eligible=False, static_sufficient=False, reason=fetched.get("reason") or "static fetch failed")
        return out
    fetch = fetched["fetch"]
    assessed = static_first.assess(spec, fetch)
    out.update(preflight_eligible=bool(assessed.get("eligible")), preflight_reason=assessed.get("reason"),
               static_status=assessed.get("status"), final_url=assessed.get("final_url"),
               sha256=assessed.get("sha256"), visible_chars=assessed.get("visible_chars"),
               target_label_hits=assessed.get("target_label_hits"), target_token_hits=assessed.get("target_token_hits"),
               redirect_hops=max(0, len(assessed.get("redirect_chain") or []) - 1))
    if assessed.get("external_block"):
        out["external_block"] = assessed["external_block"].get("kind")
    if not assessed.get("eligible"):
        out.update(static_sufficient=False, reason=assessed.get("reason"))
        return out
    answer = receipt.get("output")
    if not receipt.get("verified") or answer is None:
        out.update(static_sufficient=None, reason="no verified recorded output to ground")
        return out
    text = _visible_text(fetch.get("text") or "")
    answer = _pre_coercion_answer(answer, action.get("output_schema"))
    run_view = {"answer": answer, "error": None, "final_url": fetch.get("final_url"),
                "final_text": text[:200000], "full_text": text, "final_links": [], "requests": [],
                "evidence": [], "downloads": []}
    why = scriptgen.grounding(run_view, str(action.get("site") or spec.site or ""), spec)
    out["grounding_reason"] = why
    out["static_sufficient"] = why is None
    if why is None:
        comparison_s = browser_run_s or leaf["leaf_latency_s"]
        out["time_saved_upper_bound_s"] = max(0.0, comparison_s - float(fetched.get("fetch_s") or 0.0))
    else:
        out["reason"] = "recorded answer not grounded in static text: " + " ".join(str(why).split())[:180]
    return out


def measure_file(path: Path, workers: int = 6) -> dict:
    os.environ["ATLAS_STATIC_FIRST"] = "1"
    leaves = _leaf_rows(path)
    first_by_url = {}
    for leaf in leaves:
        first_by_url.setdefault(leaf["action"]["start_url"], _spec_from_action(leaf["action"]))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        fetched = dict(zip(first_by_url, pool.map(lambda item: _fetch_one(*item), first_by_url.items())))
    rows = [_measure_leaf(leaf, fetched[leaf["action"]["start_url"]]) for leaf in leaves]
    eligible = [r for r in rows if r.get("preflight_eligible")]
    sufficient = [r for r in rows if r.get("static_sufficient") is True]
    verified = [r for r in rows if r.get("leaf_verified") and r.get("leaf_status") == "ok"]
    savings = [r["time_saved_upper_bound_s"] for r in sufficient if "time_saved_upper_bound_s" in r]
    latencies = [r["leaf_latency_s"] for r in rows if r.get("leaf_latency_s")]
    browser_runs = [r["browser_run_s"] for r in rows if r.get("browser_run_s")]
    fetch_times = [r["fetch_s"] for r in rows if r.get("fetch_s")]
    reasons = {}
    for row in rows:
        if row.get("static_sufficient") is not True:
            key = str(row.get("reason") or row.get("preflight_reason") or "unknown")[:100]
            reasons[key] = reasons.get(key, 0) + 1
    return {"file": str(path), "leaves": len(rows), "unique_start_urls": len(first_by_url),
            "preflight_eligible": len(eligible),
            "preflight_eligible_pct": round(100.0 * len(eligible) / len(rows), 1) if rows else 0.0,
            "verified_leaves": len(verified),
            "static_sufficient": len(sufficient),
            "static_sufficient_pct_of_leaves": round(100.0 * len(sufficient) / len(rows), 1) if rows else 0.0,
            "static_sufficient_pct_of_verified": round(100.0 * len(sufficient) / len(verified), 1) if verified else 0.0,
            "median_leaf_latency_s": round(statistics.median(latencies), 3) if latencies else 0.0,
            "median_browser_run_s": round(statistics.median(browser_runs), 3) if browser_runs else 0.0,
            "median_static_fetch_s": round(statistics.median(fetch_times), 3) if fetch_times else 0.0,
            "median_time_saved_upper_bound_s": round(statistics.median(savings), 3) if savings else 0.0,
            "mean_time_saved_upper_bound_s": round(statistics.mean(savings), 3) if savings else 0.0,
            "failure_reasons": dict(sorted(reasons.items(), key=lambda item: -item[1])[:12]),
            "rows": rows}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args(argv)
    reports = [measure_file(path, workers=args.workers) for path in args.files]
    summary = {"reports": reports,
               "note": "time_saved_upper_bound compares the measured plain-GET document time with the recorded browser_run timing (falling back to total leaf latency only when browser_run is absent). It remains an upper bound: the static-DOM path still pays Chromium startup/runtime and same-host stylesheet fetches, although the implementation overlaps preflight with script preparation and reuses direct preflight bytes instead of issuing a second document GET."}
    text = json.dumps(summary, indent=2, ensure_ascii=False)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
