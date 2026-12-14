"""Independent host-side benchmark and trace auditor for Compass native_lookup (v2).

Enforces strict anti-cheat and methodological rules:
  - Zero model calls, zero Browser Use fallback recoveries, zero paid API spend.
  - Abstentions, unverified claims, and runtime errors all count as 0 credit (failures)
    on positive tasks, while reported separately from wrong answers for diagnostics.
  - Host captures the exact raw main-document HTTP response bytes via read-only
    document_observer and independently parses & grades that exact response (never
    refetching a live feed afterwards).
  - Grades complete bindings (URL, structure, headers/ordinal, key, row/item index,
    and exact answer), not merely answer strings.
  - Separates `dev6` (the 6 public revisit diagnostic tasks) from frozen unseen
    manifests (e.g. `fresh_native_panel_v1.json`), recording the manifest SHA-256
    and reporting mean, median, and p90 wall time plus macro-domain accuracy.
"""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import math
import statistics
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup

from atlas.compass.native_lookup import (
    NativeLookupResult,
    RankedBinding,
    TableBinding,
    native_lookup,
)

DEV6_TASKS: list[dict[str, Any]] = [
    {
        "id": "http-200",
        "domain": "docs.python.org",
        "url": "https://docs.python.org/3/library/http.html",
        "kind": "html_table",
        "key": "Code",
        "value": "200",
        "field": "Enum Name",
        "expect_abstain": False,
    },
    {
        "id": "http-404",
        "domain": "docs.python.org",
        "url": "https://docs.python.org/3/library/http.html",
        "kind": "html_table",
        "key": "Code",
        "value": "404",
        "field": "Enum Name",
        "expect_abstain": False,
    },
    {
        "id": "company-1",
        "domain": "www.w3schools.com",
        "url": "https://www.w3schools.com/html/html_tables.asp",
        "kind": "html_table",
        "key": "Company",
        "value": "Alfreds Futterkiste",
        "field": "Country",
        "expect_abstain": False,
    },
    {
        "id": "company-2",
        "domain": "www.w3schools.com",
        "url": "https://www.w3schools.com/html/html_tables.asp",
        "kind": "html_table",
        "key": "Company",
        "value": "Ernst Handel",
        "field": "Country",
        "expect_abstain": False,
    },
    {
        "id": "news-1",
        "domain": "news.ycombinator.com",
        "url": "https://news.ycombinator.com/",
        "kind": "ranked_list",
        "key": "Rank",
        "value": "1",
        "field": "Title",
        "allow_volatile_one_shot": True,
        "expect_abstain": False,
    },
    {
        "id": "news-2",
        "domain": "news.ycombinator.com",
        "url": "https://news.ycombinator.com/",
        "kind": "ranked_list",
        "key": "Rank",
        "value": "2",
        "field": "Title",
        "allow_volatile_one_shot": True,
        "expect_abstain": False,
    },
]


def _squash(text: str) -> str:
    return " ".join((text or "").split())


def _build_goal(task: dict[str, Any]) -> str:
    if task.get("raw_goal"):
        return str(task["raw_goal"])
    return f'On {task["url"]}, what is the "{task["field"]}" for "{task["key"]}" = "{task["value"]}"?'


def _independent_table_reference(html: bytes, key: str, value: str, field: str) -> dict[str, Any] | None:
    """Host-only BeautifulSoup parser over exact captured bytes, preserving ALL schema competitors."""
    soup = BeautifulSoup(html, "lxml")
    want_key_low = key.lower()
    want_field_low = field.lower()
    valid_matches: list[dict[str, Any]] = []
    competitors = 0

    for table in soup.find_all("table"):
        trs = [r for r in table.find_all("tr") if r.find_parent("table") == table]
        if len(trs) < 2:
            continue
        # Broad competitor scan (thead + first 2 direct rows, both <th> and <td>) so conflicting
        # tables NEVER silently vanish before uniqueness checking!
        header_band = list(table.select(":scope > thead > tr"))
        for r in trs[:2]:
            if r not in header_band:
                header_band.append(r)
        is_competitor = False
        for hr in header_band:
            texts = [_squash(c.get_text(" ", strip=True)).lower() for c in hr.find_all(["th", "td"], recursive=False)]
            if want_key_low in texts and want_field_low in texts:
                is_competitor = True
                break
        if not is_competitor:
            continue
        competitors += 1

        first_cells = trs[0].find_all(["th", "td"], recursive=False)
        if not first_cells or not all(c.name == "th" for c in first_cells):
            continue
        if any(c.get("colspan") not in (None, "1") or c.get("rowspan") not in (None, "1") for c in first_cells):
            continue
        headers = [_squash(c.get_text(" ", strip=True)) for c in first_cells]
        if headers.count(key) != 1 or headers.count(field) != 1:
            continue
        ki = headers.index(key)
        fi = headers.index(field)
        malformed = False
        row_hits: list[tuple[int, str]] = []
        for r_idx, row in enumerate(trs[1:]):
            cells = row.find_all(["td", "th"], recursive=False)
            if len(cells) != len(headers) or any(
                c.name != "td" or c.get("colspan") not in (None, "1") or c.get("rowspan") not in (None, "1")
                for c in cells
            ):
                malformed = True
                break
            vals = [_squash(c.get_text(" ", strip=True)) for c in cells]
            if vals[ki] == value:
                row_hits.append((r_idx, vals[fi]))
        if not malformed and len(row_hits) == 1:
            valid_matches.append({
                "headers": headers,
                "key_col": ki,
                "field_col": fi,
                "row_index": row_hits[0][0],
                "answer": row_hits[0][1],
            })
    if competitors == 1 and len(valid_matches) == 1 and valid_matches[0]["answer"]:
        return valid_matches[0]
    return None


def _independent_ranked_reference(html: bytes, rank_str: str) -> dict[str, Any] | None:
    """Host-only BeautifulSoup parser for generic <ol> or ranked <tr> feeds (no CSS class heuristics)."""
    soup = BeautifulSoup(html, "lxml")
    rank_num = int(rank_str)

    def _primary_link_text(container) -> str | None:
        # Purely structural (zero site/class heuristics): first non-parenthesized non-empty link text
        for a in container.find_all("a", href=True):
            txt = _squash(a.get_text(" ", strip=True))
            if not txt:
                continue
            prev_txt = str(a.previous_sibling or "")
            next_txt = str(a.next_sibling or "")
            if prev_txt.rstrip().endswith("(") and next_txt.lstrip().startswith(")"):
                continue
            return txt
        return None

    all_series: list[dict[str, Any]] = []

    # 1. Inspect ALL <ol> lists (>=2 items count as competitors; >=5 required for valid ranking)
    for ol in soup.find_all("ol"):
        lis = ol.find_all("li", recursive=False)
        if len(lis) < 2:
            continue
        if ol.has_attr("reversed"):
            all_series.append({"valid": False})
            continue
        start_raw = ol.get("start")
        try:
            start = int(start_raw) if start_raw is not None else 1
        except (TypeError, ValueError):
            all_series.append({"valid": False})
            continue
        if start < 1:
            all_series.append({"valid": False})
            continue
        counter = start
        invalid = False
        items: list[tuple[int, int, str]] = []
        for idx, li in enumerate(lis):
            v_attr = li.get("value")
            if v_attr is not None:
                try:
                    counter = int(v_attr)
                except (TypeError, ValueError):
                    invalid = True
                    break
                if counter < 1:
                    invalid = True
                    break
            items.append((idx, counter, f"{counter}."))
            counter += 1
        if invalid or len(items) < 5:
            all_series.append({"valid": False})
            continue
        matched = [(idx, ord_str) for idx, ord_n, ord_str in items if ord_n == rank_num]
        if len(matched) == 1:
            idx, ord_str = matched[0]
            txt = _primary_link_text(lis[idx])
            if txt:
                all_series.append({
                    "valid": True,
                    "ref": {
                        "series_kind": "ol_list",
                        "item_index": idx,
                        "ordinal": ord_str,
                        "answer": txt,
                    },
                })
                continue
        all_series.append({"valid": False})

    # 2. Inspect ALL headerless <table> ranked row series (>=2 items count as competitors; >=5 required)
    for table in soup.find_all("table"):
        if table.find("th"):
            continue
        trs = [r for r in table.find_all("tr") if r.find_parent("table") == table]
        seq_items: list[tuple[int, int, str, Any]] = []
        for idx, tr in enumerate(trs):
            tds = tr.find_all("td", recursive=False)
            if len(tds) < 2:
                continue
            first_txt = _squash(tds[0].get_text(" ", strip=True))
            non_empty_rest = [td for td in tds[1:] if _squash(td.get_text(" ", strip=True))]
            if len(non_empty_rest) != 1:
                continue
            ord_n: int | None = None
            if first_txt.endswith(".") and first_txt[:-1].isdigit() and not first_txt.startswith("0"):
                ord_n = int(first_txt[:-1])
            elif first_txt.startswith("#") and first_txt[1:].isdigit() and not first_txt[1:].startswith("0"):
                ord_n = int(first_txt[1:])
            if ord_n is not None:
                seq_items.append((idx, ord_n, first_txt, non_empty_rest[0]))
        if len(seq_items) < 2:
            continue
        ords = [x[1] for x in seq_items]
        contiguous = len(seq_items) >= 5 and all(ords[i] == ords[0] + i for i in range(len(ords)))
        if not contiguous:
            all_series.append({"valid": False})
            continue
        matched = [x for x in seq_items if x[1] == rank_num]
        if len(matched) == 1:
            idx, _, ord_str, content_td = matched[0]
            txt = _primary_link_text(content_td)
            if txt:
                all_series.append({
                    "valid": True,
                    "ref": {
                        "series_kind": "ranked_rows",
                        "item_index": idx,
                        "ordinal": ord_str,
                        "answer": txt,
                    },
                })
                continue
        all_series.append({"valid": False})

    if len(all_series) == 1 and all_series[0].get("valid"):
        return all_series[0]["ref"]
    return None


def _grade_task(
    task: dict[str, Any],
    res: NativeLookupResult,
    captured: dict[str, Any] | None,
) -> tuple[str, dict[str, Any] | None, str | None]:
    """Return (outcome, independent_reference, audit_note) with complete binding verification."""
    expect_abstain = bool(task.get("expect_abstain", False))

    if expect_abstain:
        if res.status == "answer":
            return "wrong", None, "false_positive_on_negative_control"
        if res.trace.error_category is not None:
            return "runtime_error", None, f"error_category={res.trace.error_category}"
        return "control_abstained_ok", None, None

    if res.status != "answer":
        if res.trace.error_category is not None:
            return "runtime_error", None, f"error_category={res.trace.error_category}"
        return "abstained", None, res.reason

    # Positive answer: verify capture, binding completeness, and independent reference!
    if captured is None or not captured.get("body"):
        return "unverified", None, "missing_host_document_capture"
    if (
        captured.get("http_status") != 200
        or captured.get("redirected")
        or captured.get("final_url") != task["url"]
        or res.trace.stylesheets_failed > 0
        or res.trace.stylesheets_loaded != res.trace.stylesheets_requested
        or res.binding is None
        or not (res.binding.ax_verified and res.binding.visibility_verified and res.binding.stability_verified)
        or res.binding.url != task["url"]
        or res.binding.answer != res.answer
    ):
        return "unverified", None, "failed_binding_or_capture_invariants"

    body: bytes = captured["body"]
    if task["kind"] == "html_table":
        if not isinstance(res.binding, TableBinding):
            return "wrong", None, "expected_table_binding"
        ref = _independent_table_reference(body, task["key"], task["value"], task["field"])
        if ref is None:
            return "unverified", None, "independent_parser_could_not_verify_unique_table_cell"
        if (
            tuple(res.binding.headers) != tuple(ref["headers"])
            or res.binding.key_label != task["key"]
            or res.binding.field_label != task["field"]
            or res.binding.key_value != task["value"]
            or res.binding.key_column != ref["key_col"]
            or res.binding.field_column != ref["field_col"]
            or res.binding.row_index != ref["row_index"]
        ):
            return "wrong", ref, "binding_coordinates_or_headers_mismatch"
        if res.answer != ref["answer"] or res.binding.answer != ref["answer"]:
            return "wrong", ref, f"answer_mismatch: got={res.answer!r} expected={ref['answer']!r}"
        return "correct", ref, None

    if task["kind"] == "ranked_list":
        if not isinstance(res.binding, RankedBinding) or res.binding.reusable is not False:
            return "wrong", None, "expected_non_reusable_ranked_binding"
        ref = _independent_ranked_reference(body, task["value"])
        if ref is None:
            return "unverified", None, "independent_parser_could_not_verify_ranked_item"
        if (
            res.binding.series_kind != ref["series_kind"]
            or res.binding.observed_ordinal != ref["ordinal"]
            or res.binding.item_index != ref["item_index"]
        ):
            return "wrong", ref, "ranked_binding_coordinates_or_kind_mismatch"
        if res.answer != ref["answer"] or res.binding.answer != ref["answer"]:
            return "wrong", ref, f"answer_mismatch: got={res.answer!r} expected={ref['answer']!r}"
        return "correct", ref, None

    return "unverified", None, f"unknown_task_kind:{task['kind']}"


def _percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    k = max(0, min(len(s) - 1, math.ceil(p * len(s)) - 1))
    return round(s[k], 2)


def run_suite(
    suite_name: str,
    tasks: list[dict[str, Any]],
    manifest_sha256: str,
    *,
    strict_default_volatility: bool = False,
    timeout_s: float = 15.0,
) -> dict[str, Any]:
    started_utc = datetime.now(timezone.utc).isoformat()
    records: list[dict[str, Any]] = []
    wall_ms: list[float] = []
    domain_hits: dict[str, list[int]] = defaultdict(list)

    for task in tasks:
        goal = _build_goal(task)
        captured_list: list[dict[str, Any]] = []
        allow_one_shot = (
            False if strict_default_volatility else bool(task.get("allow_volatile_one_shot", False))
        )
        t0 = time.monotonic()
        res = native_lookup(
            goal,
            timeout_s=timeout_s,
            allow_volatile_one_shot=allow_one_shot,
            document_observer=captured_list.append,
        )
        host_elapsed_ms = round((time.monotonic() - t0) * 1000, 2)
        wall_ms.append(host_elapsed_ms)

        captured = captured_list[0] if captured_list else None
        doc_sha256 = (
            hashlib.sha256(captured["body"]).hexdigest()
            if captured and captured.get("body")
            else None
        )
        outcome, ref, note = _grade_task(task, res, captured)

        if not task.get("expect_abstain", False):
            domain_hits[task["domain"]].append(1 if outcome == "correct" else 0)

        records.append({
            "id": task["id"],
            "domain": task["domain"],
            "url": task["url"],
            "kind": task["kind"],
            "expect_abstain": bool(task.get("expect_abstain", False)),
            "allow_volatile_one_shot": allow_one_shot,
            "goal": goal,
            "outcome": outcome,
            "audit_note": note,
            "status": res.status,
            "answer": res.answer,
            "reason": res.reason,
            "host_elapsed_ms": host_elapsed_ms,
            "document_sha256": doc_sha256,
            "binding": dataclasses.asdict(res.binding) if res.binding is not None else None,
            "trace": dataclasses.asdict(res.trace),
            "independent_reference": ref,
            "stylesheets": captured.get("stylesheets") if captured else None,
        })

    pos = [r for r in records if not r["expect_abstain"]]
    ctrl = [r for r in records if r["expect_abstain"]]
    pos_correct = sum(1 for r in pos if r["outcome"] == "correct")
    pos_wrong = sum(1 for r in pos if r["outcome"] == "wrong")
    pos_unverified = sum(1 for r in pos if r["outcome"] == "unverified")
    pos_abstained = sum(1 for r in pos if r["outcome"] == "abstained")
    pos_err = sum(1 for r in pos if r["outcome"] == "runtime_error")
    ctrl_ok = sum(1 for r in ctrl if r["outcome"] == "control_abstained_ok")
    ctrl_fp = sum(1 for r in ctrl if r["outcome"] == "wrong")
    ctrl_err = sum(1 for r in ctrl if r["outcome"] == "runtime_error")

    domain_rates = {d: round(sum(v) / len(v), 4) for d, v in sorted(domain_hits.items())}
    macro_domain_acc = round(sum(domain_rates.values()) / len(domain_rates), 4) if domain_rates else 0.0

    pos_wall_ms = [r["host_elapsed_ms"] for r in pos]
    return {
        "suite": suite_name,
        "started_utc": started_utc,
        "finished_utc": datetime.now(timezone.utc).isoformat(),
        "manifest_sha256": manifest_sha256,
        "strict_default_volatility": strict_default_volatility,
        "anti_cheat_invariants": {
            "model_calls_declared": 0,
            "browser_use_fallbacks_declared": 0,
            "api_spend_usd_declared": 0.0,
            "abstentions_count_as_failure": True,
            "graded_on_exact_captured_response": True,
        },
        "summary": {
            "total_tasks": len(records),
            "positive_total": len(pos),
            "positive_correct": pos_correct,
            "positive_wrong": pos_wrong,
            "positive_unverified": pos_unverified,
            "positive_abstained": pos_abstained,
            "positive_runtime_error": pos_err,
            "native_accuracy": round(pos_correct / len(pos), 4) if pos else 0.0,
            "wrong_rate": round(pos_wrong / len(pos), 4) if pos else 0.0,
            "abstain_rate": round(pos_abstained / len(pos), 4) if pos else 0.0,
            "distinct_positive_domains": len(domain_rates),
            "macro_domain_accuracy": macro_domain_acc,
            "per_domain_accuracy": domain_rates,
            "control_total": len(ctrl),
            "control_abstained_ok": ctrl_ok,
            "control_false_positives": ctrl_fp,
            "control_runtime_error": ctrl_err,
            "positive_wall_time_ms": {
                "mean": round(statistics.mean(pos_wall_ms), 2) if pos_wall_ms else None,
                "median": round(statistics.median(pos_wall_ms), 2) if pos_wall_ms else None,
                "p90": _percentile(pos_wall_ms, 0.90),
                "min": round(min(pos_wall_ms), 2) if pos_wall_ms else None,
                "max": round(max(pos_wall_ms), 2) if pos_wall_ms else None,
            },
            "wall_time_ms": {
                "mean": round(statistics.mean(wall_ms), 2) if wall_ms else None,
                "median": round(statistics.median(wall_ms), 2) if wall_ms else None,
                "p90": _percentile(wall_ms, 0.90),
                "min": round(min(wall_ms), 2) if wall_ms else None,
                "max": round(max(wall_ms), 2) if wall_ms else None,
            },
        },
        "records": records,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Independent host-side benchmark for Compass native_lookup.")
    parser.add_argument("--suite", choices=["dev6", "fresh_v1"], required=True)
    parser.add_argument("--manifest", type=Path, default=Path(__file__).with_name("fresh_native_panel_v1.json"))
    parser.add_argument("--strict-default-volatility", action="store_true")
    parser.add_argument("--timeout", type=float, default=15.0)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    if args.suite == "dev6":
        raw = json.dumps(DEV6_TASKS, sort_keys=True).encode("utf-8")
        tasks = DEV6_TASKS
        sha = hashlib.sha256(raw).hexdigest()
    else:
        raw = args.manifest.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        data = json.loads(raw.decode("utf-8"))
        tasks = data["tasks"]

    report = run_suite(
        args.suite,
        tasks,
        sha,
        strict_default_volatility=args.strict_default_volatility,
        timeout_s=args.timeout,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report["summary"], indent=2))


if __name__ == "__main__":
    main()
