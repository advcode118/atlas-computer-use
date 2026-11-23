"""CLI summariser for ATLAS_LOOK escalation records.

Usage:
    cd atlas && python -m tools.escalation_report [paths...] [--json] [--top N]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from typing import Any
from urllib.parse import urlsplit

from atlas.escalation import load_escalations

_KNOWN_EXTS: tuple[str, ...] = (
    ".html",
    ".htm",
    ".php",
    ".aspx",
    ".jsp",
    ".md",
    ".json",
    ".xml",
    ".txt",
    ".pdf",
)

_STRUCTURAL_SEGMENTS: frozenset[str] = frozenset(
    {
        "about",
        "api",
        "blog",
        "class",
        "classes",
        "cli",
        "command",
        "commands",
        "current",
        "data-sources",
        "doc",
        "docs",
        "documentation",
        "en",
        "en-us",
        "function",
        "functions",
        "guide",
        "guides",
        "help",
        "home",
        "index",
        "item",
        "items",
        "language",
        "latest",
        "library",
        "manual",
        "module",
        "modules",
        "news",
        "packages",
        "page",
        "pages",
        "pricing",
        "product",
        "products",
        "providers",
        "ref",
        "reference",
        "resources",
        "search",
        "secrets",
        "sitemap",
        "stable",
        "support",
        "tutorial",
        "tutorials",
        "user",
        "users",
        "wiki",
    }
)

_RE_DIGITS = re.compile(r"^\d+$")
_RE_VERSION = re.compile(r"^v?\d+(?:\.\d+)+(?:[a-z0-9._-]*)?$|^v\d+$", re.IGNORECASE)
_RE_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)
_RE_HEX_ID = re.compile(r"^(?=.*\d)[0-9a-f]{8,}$", re.IGNORECASE)


def _split_ext(segment: str) -> tuple[str, str]:
    lower = segment.lower()
    for ext in _KNOWN_EXTS:
        if lower.endswith(ext) and len(segment) > len(ext):
            return segment[: -len(ext)], ext
    return segment, ""


def _normalize_segment(segment: str, *, is_last: bool) -> str:
    stem, ext = _split_ext(segment)
    lower_stem = stem.lower()

    if _RE_DIGITS.match(lower_stem) or _RE_UUID.match(lower_stem) or _RE_HEX_ID.match(lower_stem):
        return f"<id>{ext}"
    if _RE_VERSION.match(lower_stem):
        return f"<ver>{ext}"
    if lower_stem in _STRUCTURAL_SEGMENTS and not ext:
        return lower_stem

    if is_last:
        if lower_stem in _STRUCTURAL_SEGMENTS:
            return f"{lower_stem}{ext}"
        return f"<slug>{ext}"

    # Intermediate dynamic segments: package@ver, dotted names, mixed-case slugs, long or digit-bearing slugs.
    if (
        "@" in stem
        or "." in stem
        or any(ch.isdigit() for ch in stem)
        or len(stem) > 24
        or stem.count("-") >= 2
        or (any(c.isupper() for c in stem) and any(c.islower() for c in stem) and not stem.istitle())
    ):
        return f"<slug>{ext}"
    return f"{lower_stem}{ext}"


def normalize_url_pattern(url: str | None) -> str:
    """Normalise a URL into a host-free path pattern with ids/versions/slugs collapsed."""
    if not url or not isinstance(url, str):
        return "<none>"
    raw = url.strip()
    if not raw:
        return "<none>"

    parsed = urlsplit(raw)
    path = parsed.path or "/"
    segments = [seg for seg in path.split("/") if seg]
    if not segments:
        return "/"

    norm = [_normalize_segment(seg, is_last=(idx == len(segments) - 1)) for idx, seg in enumerate(segments)]
    return "/" + "/".join(norm)


def classify_error(rec: dict[str, Any]) -> str:
    """Map a record's reason_detail (plus status/reason) into a coarse error class."""
    detail = str(rec.get("reason_detail") or "").lower()
    reason = str(rec.get("reason") or "").lower()
    observed = rec.get("observed") if isinstance(rec.get("observed"), dict) else {}
    status = observed.get("status")

    if "consent" in detail or "cookie banner" in detail or "cookie wall" in detail or "gdpr" in detail:
        return "consent-blocked"
    if "404" in detail or "not found" in detail or status == 404:
        return "404"
    if (
        "search-results-page" in detail
        or "search results page" in detail
        or "search result" in detail
        or "search_results" in detail
        or "ended on search" in detail
        or "still on search" in detail
    ):
        return "search-results-page"
    if (
        "unmapped" in detail
        or "no template" in detail
        or "unknown page kind" in detail
        or "not in map" in detail
        or "not in site map" in detail
        or "missing from map" in detail
        or reason == "unmapped_url"
    ):
        return "unmapped"
    if (
        "value-not-visible" in detail
        or "value not visible" in detail
        or "not visible" in detail
        or "collapsed" in detail
        or "hidden" in detail
        or "not found in text" in detail
        or "answer absent" in detail
        or "empty extract" in detail
        or "missing value" in detail
    ):
        return "value-not-visible"
    if "403" in detail or "forbidden" in detail or "access denied" in detail or status == 403:
        return "403-blocked"
    if "429" in detail or "rate limit" in detail or status == 429:
        return "429-rate-limit"
    if (
        any(code in detail for code in ("500", "502", "503", "504"))
        or (isinstance(status, int) and status >= 500)
    ):
        return "5xx-server-error"
    if "timeout" in detail or "timed out" in detail or "waiting for locator" in detail or reason == "locator_timeout":
        return "timeout"
    if reason == "guard" or "guard" in detail or "max steps" in detail or "budget" in detail:
        return "guard-limit"
    if reason == "script_error" or "exception" in detail or "error:" in detail:
        return "script-exception"
    return "other"


def _last_step_action(rec: dict[str, Any]) -> str:
    steps = rec.get("steps")
    if isinstance(steps, list) and steps:
        last = steps[-1]
        if isinstance(last, dict):
            action = str(last.get("action") or "").strip().lower()
            if action:
                return action
    return "none"


def pattern_signature(rec: dict[str, Any]) -> tuple[str, str, str, bool, str]:
    """Return normalised signature: (reason, url_pattern, last_action, consent_dismissed, error_class)."""
    reason = str(rec.get("reason") or "other").strip().lower() or "other"
    observed = rec.get("observed") if isinstance(rec.get("observed"), dict) else {}
    url = observed.get("url") or rec.get("final_url") or ""
    url_pat = normalize_url_pattern(url)
    last_action = _last_step_action(rec)
    consent_dismissed = bool(observed.get("consent_dismissed", False))
    err_class = classify_error(rec)
    return (reason, url_pat, last_action, consent_dismissed, err_class)


def suggest_fix(signature: tuple[str, str, str, bool, str]) -> str:
    """Rule table mapping a normalised failure signature to a general remediation suggestion."""
    reason, _url_pat, _last_action, consent_dismissed, err_class = signature

    if err_class == "consent-blocked":
        return "dismiss consent before reading"
    if err_class == "404":
        return "navigate from sitemap/map URL types instead of constructing URLs"
    if err_class == "search-results-page":
        return "follow first in-site result before extracting"
    if err_class == "unmapped" or reason == "unmapped_url":
        return "run stale.heal on new URL types"
    if consent_dismissed:
        return "dismiss consent before reading"
    if err_class == "value-not-visible":
        return "expand collapsed sections / read a11y tree"
    if err_class == "timeout" or reason == "locator_timeout":
        return "use stable semantic/a11y locators and wait for hydration before interacting"
    if err_class == "403-blocked":
        return "check site auth state and request headers before direct navigation"
    if err_class == "429-rate-limit":
        return "throttle requests and reuse cached site map pages"
    if err_class == "5xx-server-error":
        return "retry transient 5xx responses with backoff before escalating"
    if err_class == "guard-limit" or reason == "guard":
        return "tighten step budget and stop early once target evidence is visible"
    if err_class == "script-exception" or reason == "script_error":
        return "validate selectors and null-guard DOM queries in generated scripts"
    return "inspect observed snapshot and add a general recovery rule"


def holdout_split(
    records: list[dict[str, Any]],
    key: str = "site",
    *,
    holdout_fraction: float = 0.25,
    seed: int = 0,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Group-preserving deterministic train/holdout split keyed by ``key`` (default: site).

    All records with the same ``rec.get(key)`` stay on the same side of the split so
    fixes proposed on ``train`` can be validated on unseen sites/groups in ``holdout``.
    """
    if not records:
        return [], []

    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rec in records:
        group_val = str(rec.get(key) or "")
        groups[group_val].append(rec)

    distinct_keys = sorted(groups.keys())
    if len(distinct_keys) <= 1:
        return list(records), []

    # Deterministic order using sha256(seed:key) so results do not depend on input order.
    ranked = sorted(
        distinct_keys,
        key=lambda k: hashlib.sha256(f"{seed}:{k}".encode("utf-8")).hexdigest(),
    )
    n_holdout = max(1, min(len(ranked) - 1, round(len(ranked) * holdout_fraction)))
    holdout_keys = set(ranked[:n_holdout])

    train: list[dict[str, Any]] = []
    holdout: list[dict[str, Any]] = []
    for rec in records:
        group_val = str(rec.get(key) or "")
        if group_val in holdout_keys:
            holdout.append(rec)
        else:
            train.append(rec)
    return train, holdout


def _mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    pos = (q / 100.0) * (len(ordered) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    frac = pos - lo
    return float(ordered[lo] + frac * (ordered[hi] - ordered[lo]))


def _safe_float(val: Any) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return 0.0


def _safe_int(val: Any) -> int:
    try:
        return int(val)
    except (TypeError, ValueError):
        return 0


def _task_ident(rec: dict[str, Any]) -> str:
    tid = str(rec.get("task_id") or "").strip()
    if tid:
        return tid
    site = str(rec.get("site") or "").strip()
    task = str(rec.get("task") or "").strip()[:60]
    return f"{site}:{task}" if task else ""


def build_report(records: list[dict[str, Any]], *, top: int = 10) -> dict[str, Any]:
    """Compute summary statistics, recurring failure patterns, and overfit checks."""
    n = len(records)
    if n == 0:
        return {
            "message": "No escalation records found.",
            "totals": {
                "records": 0,
                "by_outcome": {},
                "by_highest_rung": {},
                "rung_2_solve_rate": {"reached": 0, "solved": 0, "rate": None},
                "rung_3_solve_rate": {"reached": 0, "solved": 0, "rate": None},
                "extra_calls": {"mean": 0.0, "p90": 0.0, "total": 0},
                "extra_seconds": {"mean": 0.0, "p90": 0.0, "total": 0.0},
            },
            "by_site": {},
            "by_reason": {},
            "patterns": [],
            "suggested_fixes": [],
        }

    by_outcome: Counter[str] = Counter()
    by_rung: Counter[int] = Counter()
    calls_list: list[float] = []
    seconds_list: list[float] = []

    rung2_reached = 0
    rung2_solved = 0
    rung3_reached = 0
    rung3_solved = 0

    site_buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    reason_buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    pattern_buckets: dict[tuple[str, str, str, bool, str], list[dict[str, Any]]] = defaultdict(list)
    fix_buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for rec in records:
        outcome = str(rec.get("outcome") or "error")
        rung = _safe_int(rec.get("rung", 1))
        calls = _safe_int(rec.get("calls", 0))
        seconds = _safe_float(rec.get("seconds", 0.0))
        site = str(rec.get("site") or "<unknown>")
        reason = str(rec.get("reason") or "other")

        by_outcome[outcome] += 1
        by_rung[rung] += 1
        calls_list.append(float(calls))
        seconds_list.append(seconds)

        if rung >= 2:
            rung2_reached += 1
            if rung == 2 and outcome == "script_fixed":
                rung2_solved += 1
        if rung >= 3:
            rung3_reached += 1
            if rung == 3 and outcome in ("fallback_answer", "script_fixed"):
                rung3_solved += 1

        site_buckets[site].append(rec)
        reason_buckets[reason].append(rec)

        sig = pattern_signature(rec)
        pattern_buckets[sig].append(rec)
        fix_buckets[suggest_fix(sig)].append(rec)

    by_site: dict[str, dict[str, Any]] = {}
    for site, rows in sorted(site_buckets.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        secs = [_safe_float(r.get("seconds", 0.0)) for r in rows]
        cals = [float(_safe_int(r.get("calls", 0))) for r in rows]
        outcomes = Counter(str(r.get("outcome") or "error") for r in rows)
        by_site[site] = {
            "count": len(rows),
            "outcomes": dict(sorted(outcomes.items())),
            "mean_calls": round(_mean(cals), 3),
            "mean_seconds": round(_mean(secs), 3),
        }

    by_reason: dict[str, dict[str, Any]] = {}
    for reason, rows in sorted(reason_buckets.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        secs = [_safe_float(r.get("seconds", 0.0)) for r in rows]
        outcomes = Counter(str(r.get("outcome") or "error") for r in rows)
        by_reason[reason] = {
            "count": len(rows),
            "outcomes": dict(sorted(outcomes.items())),
            "mean_seconds": round(_mean(secs), 3),
        }

    suggested_fixes_map: dict[str, dict[str, Any]] = {}
    for fix, rows in fix_buckets.items():
        sites = sorted({str(r.get("site") or "").strip() for r in rows if str(r.get("site") or "").strip()})
        tasks = sorted({t for r in rows if (t := _task_ident(r))})
        is_general = len(sites) >= 2
        suggested_fixes_map[fix] = {
            "fix": fix,
            "records": len(rows),
            "site_count": len(sites),
            "sites": sites,
            "task_count": len(tasks),
            "tasks": tasks,
            "general": is_general,
            "label": "general" if is_general else "site-specific (risk of overfit)",
        }

    suggested_fixes = sorted(
        suggested_fixes_map.values(),
        key=lambda item: (-item["site_count"], -item["records"], item["fix"]),
    )

    patterns: list[dict[str, Any]] = []
    for sig, rows in pattern_buckets.items():
        total_sec = sum(_safe_float(r.get("seconds", 0.0)) for r in rows)
        sites = sorted({str(r.get("site") or "").strip() for r in rows if str(r.get("site") or "").strip()})
        example_task_ids: list[str] = []
        seen_tids: set[str] = set()
        for r in rows:
            tid = _task_ident(r)
            if tid and tid not in seen_tids:
                seen_tids.add(tid)
                example_task_ids.append(tid)
            if len(example_task_ids) >= 5:
                break
        fix = suggest_fix(sig)
        fix_info = suggested_fixes_map[fix]
        patterns.append(
            {
                "signature": {
                    "reason": sig[0],
                    "url_pattern": sig[1],
                    "last_action": sig[2],
                    "consent_dismissed": sig[3],
                    "error_class": sig[4],
                },
                "count": len(rows),
                "total_seconds": round(total_sec, 3),
                "mean_seconds": round(total_sec / len(rows), 3),
                "sites": sites,
                "example_task_ids": example_task_ids,
                "suggested_fix": fix,
                "fix_support": {
                    "site_count": fix_info["site_count"],
                    "task_count": fix_info["task_count"],
                    "general": fix_info["general"],
                    "label": fix_info["label"],
                },
            }
        )

    patterns.sort(
        key=lambda p: (
            -p["count"],
            -p["total_seconds"],
            p["signature"]["reason"],
            p["signature"]["url_pattern"],
            p["signature"]["error_class"],
        )
    )
    if top > 0:
        patterns = patterns[:top]

    return {
        "totals": {
            "records": n,
            "by_outcome": dict(sorted(by_outcome.items())),
            "by_highest_rung": {str(k): by_rung[k] for k in sorted(by_rung.keys())},
            "rung_2_solve_rate": {
                "reached": rung2_reached,
                "solved": rung2_solved,
                "rate": round(rung2_solved / rung2_reached, 4) if rung2_reached else None,
            },
            "rung_3_solve_rate": {
                "reached": rung3_reached,
                "solved": rung3_solved,
                "rate": round(rung3_solved / rung3_reached, 4) if rung3_reached else None,
            },
            "extra_calls": {
                "mean": round(_mean(calls_list), 3),
                "p90": round(_percentile(calls_list, 90.0), 3),
                "total": int(sum(calls_list)),
            },
            "extra_seconds": {
                "mean": round(_mean(seconds_list), 3),
                "p90": round(_percentile(seconds_list, 90.0), 3),
                "total": round(sum(seconds_list), 3),
            },
        },
        "by_site": by_site,
        "by_reason": by_reason,
        "patterns": patterns,
        "suggested_fixes": suggested_fixes,
    }


def _fmt_rate(bucket: dict[str, Any]) -> str:
    reached = bucket["reached"]
    solved = bucket["solved"]
    rate = bucket["rate"]
    if rate is None:
        return "n/a (0 reached)"
    return f"{solved}/{reached} ({rate * 100:.1f}%)"


def format_report(report: dict[str, Any]) -> str:
    """Format a report dict produced by ``build_report`` into human-readable text."""
    totals = report["totals"]
    if totals["records"] == 0:
        return report.get("message") or "No escalation records found."

    lines: list[str] = []
    lines.append("=== ATLAS_LOOK Escalation Report ===")
    lines.append(f"Total records: {totals['records']}")
    outcomes_str = ", ".join(f"{k}={v}" for k, v in totals["by_outcome"].items())
    rungs_str = ", ".join(f"rung_{k}={v}" for k, v in totals["by_highest_rung"].items())
    lines.append(f"By outcome: {outcomes_str}")
    lines.append(f"By highest rung: {rungs_str}")
    lines.append(f"Rung 2 solve rate: {_fmt_rate(totals['rung_2_solve_rate'])}")
    lines.append(f"Rung 3 solve rate: {_fmt_rate(totals['rung_3_solve_rate'])}")
    ec = totals["extra_calls"]
    es = totals["extra_seconds"]
    lines.append(f"Extra calls: mean={ec['mean']:.2f}, p90={ec['p90']:.2f} (total={ec['total']})")
    lines.append(f"Extra seconds: mean={es['mean']:.2f}s, p90={es['p90']:.2f}s (total={es['total']:.2f}s)")

    lines.append("")
    lines.append("--- By Site ---")
    for site, info in report["by_site"].items():
        oc = ", ".join(f"{k}={v}" for k, v in info["outcomes"].items())
        lines.append(
            f"  {site}: {info['count']} records (mean {info['mean_calls']:.2f} calls, "
            f"{info['mean_seconds']:.2f}s) [{oc}]"
        )

    lines.append("")
    lines.append("--- By Reason ---")
    for reason, info in report["by_reason"].items():
        oc = ", ".join(f"{k}={v}" for k, v in info["outcomes"].items())
        lines.append(f"  {reason}: {info['count']} records (mean {info['mean_seconds']:.2f}s) [{oc}]")

    lines.append("")
    lines.append("--- Recurring Failure Patterns ---")
    for idx, pat in enumerate(report["patterns"], start=1):
        sig = pat["signature"]
        sites_str = ", ".join(pat["sites"]) or "<none>"
        tasks_str = ", ".join(pat["example_task_ids"]) or "<none>"
        lines.append(
            f"  {idx}. count={pat['count']} extra_s={pat['total_seconds']:.2f}s | "
            f"reason={sig['reason']} url={sig['url_pattern']} last_action={sig['last_action']} "
            f"consent_dismissed={sig['consent_dismissed']} error={sig['error_class']}"
        )
        lines.append(f"     sites: {sites_str}")
        lines.append(f"     tasks: {tasks_str}")
        lines.append(f"     SUGGESTED GENERAL FIX: {pat['suggested_fix']} [{pat['fix_support']['label']}]")

    lines.append("")
    lines.append("--- Suggested Fixes (Overfit Check) ---")
    for item in report["suggested_fixes"]:
        lines.append(
            f"  - [{item['label']}] {item['site_count']} site(s), {item['task_count']} task(s) "
            f"({item['records']} record(s)): {item['fix']}"
        )

    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tools.escalation_report",
        description="Summarise ATLAS_LOOK escalation JSONL logs and rank recurring failure patterns.",
    )
    parser.add_argument("paths", nargs="*", help="JSONL file(s) or directory(ies). Defaults to ATLAS_ESCALATION_LOG.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit machine-readable JSON.")
    parser.add_argument("--top", type=int, default=10, help="Maximum recurring patterns to show (default: 10).")
    args = parser.parse_args(argv)

    records = load_escalations(args.paths if args.paths else None)
    report = build_report(records, top=args.top)

    if args.as_json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(format_report(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
