"""Independent host-side benchmark and strict complete-binding grader for Compass native_lookup (v4).

Enforces strict anti-cheat and measurement integrity rules:
  - Process-isolated worker (`atlas/eval/native_lookup_worker.py`) with stripped provider
    credentials and startup `sys.meta_path` import blocker installed BEFORE candidate import.
  - Candidate receives ONLY the current task goal (never the manifest or expected answers).
  - Abstentions, unverified claims, and runtime errors all count as 0 credit (failures)
    on positive tasks, while reported separately from wrong answers for diagnostics.
  - Inline-preserving HTML cell text extraction (preserves `<code>true</code>.` -> `true.`,
    inserts separators only on real structural block/break boundaries).
  - Strict runtime type & complete-binding validation (table_index/root_index, headers,
    column coordinates, row/item index, series_kind, series_length, observed_ordinal,
    answer, route_volatility, reusable flag, positive captured_at, clean trace & capture).
  - Retains complete raw captured HTML + metadata evidence per task for independent audit.
  - Supports versioned offline regrading (`--regrade-report`) over retained evidence without
    altering historical reports.
"""
from __future__ import annotations

import argparse
import base64
import dataclasses
import hashlib
import json
import math
import os
import re
import statistics
import subprocess
import sys
import time
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup, NavigableString, Tag

from atlas.compass.native_lookup_types import (
    LookupTrace,
    NativeLookupResult,
    RankedBinding,
    TableBinding,
)

GRADER_VERSION = "v4"

_FORBIDDEN_MODEL_MODULES = frozenset({
    "openai",
    "anthropic",
    "browser_use",
    "litellm",
    "langchain",
    "langchain_core",
    "langchain_openai",
    "langchain_anthropic",
})
_STRIPPED_ENV_KEYS = frozenset({
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "AZURE_OPENAI_API_KEY",
    "OPENROUTER_API_KEY",
})
_BLOCK_BREAK_TAGS = frozenset({"br", "p", "div", "li", "tr", "dt", "dd", "h1", "h2", "h3", "h4", "h5", "h6", "pre", "blockquote"})
_HIDDEN_STYLE_RE = re.compile(r"(?:display\s*:\s*none|visibility\s*:\s*hidden)", re.I)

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


class _ForbiddenImportBlocker:
    """Host-level meta_path guard proving LLM / Browser Use libraries cannot be imported during a native run."""

    def find_spec(self, fullname: str, path=None, target=None):
        top = fullname.split(".", 1)[0]
        if top in _FORBIDDEN_MODEL_MODULES:
            raise RuntimeError(f"forbidden_llm_or_fallback_import:{fullname}")
        return None


@contextmanager
def _enforce_zero_llm_runtime():
    already = [m for m in _FORBIDDEN_MODEL_MODULES if m in sys.modules]
    if already:
        raise RuntimeError(f"forbidden_modules_already_loaded:{sorted(already)}")
    blocker = _ForbiddenImportBlocker()
    sys.meta_path.insert(0, blocker)
    try:
        yield
    finally:
        if blocker in sys.meta_path:
            sys.meta_path.remove(blocker)
    loaded_after = [m for m in _FORBIDDEN_MODEL_MODULES if m in sys.modules]
    if loaded_after:
        raise RuntimeError(f"forbidden_modules_loaded_during_run:{sorted(loaded_after)}")


def _squash(text: str) -> str:
    return " ".join((text or "").split())


def _inline_preserving_text(node: Tag | NavigableString) -> str:
    """Extract rendered-equivalent text: preserve inline adjacency (`<code>true</code>.` -> `true.`),
    inserting whitespace separators ONLY at actual block/line-break boundaries.
    """
    parts: list[str] = []

    def walk(el: Tag | NavigableString) -> None:
        if isinstance(el, NavigableString):
            parts.append(str(el))
            return
        if not isinstance(el, Tag):
            return
        if el.name in {"script", "style", "noscript", "template"}:
            return
        if el.name == "br":
            parts.append(" ")
            return
        is_block = el.name in _BLOCK_BREAK_TAGS
        if is_block:
            parts.append(" ")
        for child in el.children:
            walk(child)
        if is_block:
            parts.append(" ")

    walk(node)
    return _squash("".join(parts))


def _is_statically_hidden(tag: Tag) -> bool:
    if tag.has_attr("hidden") or tag.has_attr("inert"):
        return True
    if str(tag.get("aria-hidden", "")).strip().lower() == "true":
        return True
    style = str(tag.get("style", ""))
    return bool(_HIDDEN_STYLE_RE.search(style))


def _quote_slot(val: str) -> str:
    if '"' not in val:
        return f'"{val}"'
    if "'" not in val:
        return f"'{val}'"
    return val


def _build_goal(task: dict[str, Any]) -> str:
    if task.get("raw_goal"):
        return str(task["raw_goal"])
    return (
        f'On {task["url"]}, what is the {_quote_slot(task["field"])} '
        f'for {_quote_slot(task["key"])} = {_quote_slot(task["value"])}?'
    )


def _independent_table_reference(html: bytes, key: str, value: str, field: str) -> dict[str, Any] | None:
    """Host-only BeautifulSoup parser over exact captured bytes, preserving ALL schema competitors
    (including tables with leading empty rows, <td> headers, and split multi-level header bands).
    """
    soup = BeautifulSoup(html, "lxml")
    want_key_low = key.lower()
    want_field_low = field.lower()
    valid_matches: list[dict[str, Any]] = []
    competitors = 0

    for t_idx, table in enumerate(soup.find_all("table")):
        trs = [r for r in table.find_all("tr") if r.find_parent("table") == table]
        if len(trs) < 2:
            continue
        # Skip structurally inert zero-cell <tr></tr> rows FIRST so leading empty rows never hide competitors!
        non_empty_rows = []
        for r in trs:
            cs = r.find_all(["th", "td"], recursive=False)
            if not cs and not _inline_preserving_text(r):
                continue
            non_empty_rows.append((r, cs))
        if len(non_empty_rows) < 2:
            continue

        # Broad competitor scan: ALL thead rows + first 5 non-empty direct rows, union of labels
        header_band = list(table.select(":scope > thead > tr"))
        for r, _ in non_empty_rows[:5]:
            if r not in header_band:
                header_band.append(r)
        band_union: set[str] = set()
        for hr in header_band:
            for c in hr.find_all(["th", "td"], recursive=False):
                lbl = _inline_preserving_text(c).lower()
                if lbl:
                    band_union.add(lbl)
        if want_key_low not in band_union or want_field_low not in band_union:
            continue
        competitors += 1

        if table.find("table") or table.find("tfoot"):
            continue
        first_cells = non_empty_rows[0][1]
        if not first_cells or not all(c.name == "th" for c in first_cells):
            continue
        if any(c.get("colspan") not in (None, "1") or c.get("rowspan") not in (None, "1") for c in first_cells):
            continue
        headers = [_inline_preserving_text(c) for c in first_cells]
        if headers.count(key) != 1 or headers.count(field) != 1:
            continue
        ki = headers.index(key)
        fi = headers.index(field)
        malformed = False
        row_hits: list[tuple[int, str]] = []
        for r_idx, (_, cells) in enumerate(non_empty_rows[1:]):
            if len(cells) != len(headers) or any(
                c.name != "td" or c.get("colspan") not in (None, "1") or c.get("rowspan") not in (None, "1")
                for c in cells
            ):
                malformed = True
                break
            vals = [_inline_preserving_text(c) for c in cells]
            if vals[ki] == value:
                row_hits.append((r_idx, vals[fi]))
        if not malformed and len(row_hits) == 1:
            valid_matches.append({
                "table_index": t_idx,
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
    """Host-only BeautifulSoup parser for generic <ol> or ranked <tr> feeds (no CSS class heuristics;
    enforces unique primary title link, contiguous numbering, and zero competing series).
    """
    soup = BeautifulSoup(html, "lxml")
    rank_num = int(rank_str)

    def _is_parenthesized_link(a: Tag, container: Tag) -> bool:
        prev_txt = str(a.previous_sibling or "")
        next_txt = str(a.next_sibling or "")
        if prev_txt.rstrip().endswith("(") and next_txt.lstrip().startswith(")"):
            return True
        cur = a.parent
        while isinstance(cur, Tag) and cur != container:
            t = _inline_preserving_text(cur)
            if t.startswith("(") and t.endswith(")") and _inline_preserving_text(a) in t:
                return True
            cur = cur.parent
        return False

    def _unique_primary_title(container: Tag) -> str | None:
        headings = [h for h in container.find_all(["h1", "h2", "h3", "h4", "h5", "h6"]) if not _is_statically_hidden(h) and _inline_preserving_text(h)]
        if len(headings) == 1:
            return _inline_preserving_text(headings[0])
        if len(headings) > 1:
            return None
        primary: list[str] = []
        for a in container.find_all("a", href=True):
            if _is_statically_hidden(a):
                continue
            txt = _inline_preserving_text(a)
            if not txt or _is_parenthesized_link(a, container):
                continue
            primary.append(txt)
        if len(primary) == 1:
            cell_no_parens = _squash(re.sub(r"\([^)]*\)", "", _inline_preserving_text(container)))
            if cell_no_parens == primary[0]:
                return primary[0]
        return None

    all_series: list[dict[str, Any]] = []

    # 1. Inspect ALL <ol> lists (>=2 visible items count as competitors; >=5 contiguous required)
    for o_idx, ol in enumerate(soup.find_all("ol")):
        if _is_statically_hidden(ol):
            continue
        all_lis = ol.find_all("li", recursive=False)
        vis_lis = [(idx, li) for idx, li in enumerate(all_lis) if not _is_statically_hidden(li)]
        if len(vis_lis) < 2:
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
        items: list[tuple[int, int, str, Tag]] = []
        for phys_idx, li in vis_lis:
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
            items.append((phys_idx, counter, f"{counter}.", li))
            counter += 1
        ords = [x[1] for x in items]
        contiguous = (
            not invalid
            and len(items) >= 5
            and len(set(ords)) == len(ords)
            and all(ords[i] == ords[0] + i for i in range(len(ords)))
        )
        if not contiguous:
            all_series.append({"valid": False})
            continue
        matched = [x for x in items if x[1] == rank_num]
        if len(matched) == 1:
            phys_idx, _, ord_str, li = matched[0]
            txt = _unique_primary_title(li)
            if txt:
                all_series.append({
                    "valid": True,
                    "ref": {
                        "series_kind": "ol_list",
                        "root_index": o_idx,
                        "series_length": len(items),
                        "item_index": phys_idx,
                        "ordinal": ord_str,
                        "answer": txt,
                    },
                })
                continue
        all_series.append({"valid": False})

    # 2. Inspect ALL headerless <table> ranked row series (>=2 items count as competitors; >=5 contiguous required)
    for t_idx, table in enumerate(soup.find_all("table")):
        if _is_statically_hidden(table) or table.find("th"):
            continue
        trs = [r for r in table.find_all("tr") if r.find_parent("table") == table]
        seq_items: list[tuple[int, int, str, Tag]] = []
        for idx, tr in enumerate(trs):
            if _is_statically_hidden(tr):
                continue
            tds = [td for td in tr.find_all("td", recursive=False) if not _is_statically_hidden(td)]
            if len(tds) < 2:
                continue
            first_txt = _inline_preserving_text(tds[0])
            non_empty_rest = [td for td in tds[1:] if _inline_preserving_text(td)]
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
            txt = _unique_primary_title(content_td)
            if txt:
                all_series.append({
                    "valid": True,
                    "ref": {
                        "series_kind": "ranked_rows",
                        "root_index": t_idx,
                        "series_length": len(seq_items),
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


def _is_strict_int(v: Any) -> bool:
    return type(v) is int


def _is_positive_number(v: Any) -> bool:
    return type(v) in (int, float) and math.isfinite(v) and v > 0


def _grade_task(
    task: dict[str, Any],
    res: NativeLookupResult,
    captured: dict[str, Any] | None,
) -> tuple[str, dict[str, Any] | None, str | None]:
    """Return (outcome, independent_reference, audit_note) with strict runtime type & complete binding checks."""
    expect_abstain = bool(task.get("expect_abstain", False))

    if expect_abstain:
        if res.status == "answer":
            return "wrong", None, "false_positive_on_negative_control"
        if res.trace.error_category is not None:
            return "runtime_error", None, f"error_category={res.trace.error_category}"
        expected_reasons = task.get("expected_reasons")
        if expected_reasons:
            if res.reason in expected_reasons:
                return "control_abstained_ok", None, f"matched_expected_reason:{res.reason}"
            return "control_abstained_other_reason", None, f"expected={expected_reasons} got={res.reason}"
        return "control_abstained_ok", None, None

    if res.status != "answer":
        if res.trace.error_category is not None:
            return "runtime_error", None, f"error_category={res.trace.error_category}"
        return "abstained", None, res.reason

    # Positive answer: strict trace, capture provenance, and binding runtime-type invariants!
    if captured is None or not captured.get("body"):
        return "unverified", None, "missing_host_document_capture"

    cap_mime = captured.get("mime")
    if cap_mime is None and isinstance(captured.get("headers"), dict):
        ct_hdr = next((v for k, v in captured["headers"].items() if k.lower() == "content-type"), "")
        cap_mime = str(ct_hdr).split(";")[0].strip().lower()

    if (
        captured.get("http_status") != 200
        or captured.get("redirected") is not False
        or captured.get("response_url", task["url"]) != task["url"]
        or captured.get("final_url") != task["url"]
        or cap_mime != "text/html"
        or res.trace.http_status != 200
        or res.trace.url != task["url"]
        or res.trace.final_url != task["url"]
        or res.trace.error_category is not None
        or res.trace.rejection_reason is not None
        or not _is_strict_int(res.trace.stylesheets_requested)
        or not _is_strict_int(res.trace.stylesheets_loaded)
        or not _is_strict_int(res.trace.stylesheets_failed)
        or res.trace.stylesheets_failed != 0
        or res.trace.stylesheets_loaded != res.trace.stylesheets_requested
        or res.binding is None
        or res.binding.ax_verified is not True
        or res.binding.visibility_verified is not True
        or res.binding.stability_verified is not True
        or not _is_positive_number(res.binding.captured_at)
        or res.binding.url != task["url"]
        or res.binding.answer != res.answer
    ):
        return "unverified", None, "failed_binding_trace_or_capture_invariants"

    body: bytes = captured["body"]
    if task["kind"] == "html_table":
        if not isinstance(res.binding, TableBinding):
            return "wrong", None, "expected_table_binding"
        if (
            res.binding.structure != "html_table"
            or res.binding.reusable is not True
            or res.binding.route_volatility not in {"low", "medium"}
            or not _is_strict_int(res.binding.table_index)
            or not _is_strict_int(res.binding.key_column)
            or not _is_strict_int(res.binding.field_column)
            or not _is_strict_int(res.binding.row_index)
        ):
            return "wrong", None, "invalid_table_binding_types_or_metadata"
        ref = _independent_table_reference(body, task["key"], task["value"], task["field"])
        if ref is None:
            return "unverified", None, "independent_parser_could_not_verify_unique_table_cell"
        if (
            res.binding.table_index != ref["table_index"]
            or tuple(res.binding.headers) != tuple(ref["headers"])
            or res.binding.key_label != task["key"]
            or res.binding.field_label != task["field"]
            or res.binding.key_value != task["value"]
            or res.binding.key_column != ref["key_col"]
            or res.binding.field_column != ref["field_col"]
            or res.binding.row_index != ref["row_index"]
        ):
            return "wrong", ref, "binding_coordinates_ownership_or_headers_mismatch"
        if res.answer != ref["answer"] or res.binding.answer != ref["answer"]:
            return "wrong", ref, f"answer_mismatch: got={res.answer!r} expected={ref['answer']!r}"
        return "correct", ref, None

    if task["kind"] == "ranked_list":
        if not isinstance(res.binding, RankedBinding):
            return "wrong", None, "expected_ranked_binding"
        if (
            res.binding.structure != "ranked_list"
            or res.binding.reusable is not False
            or res.binding.series_kind not in {"ol_list", "ranked_rows"}
            or res.binding.route_volatility not in {"low", "medium", "high"}
            or not _is_strict_int(res.binding.root_index)
            or not _is_strict_int(res.binding.series_length)
            or not _is_strict_int(res.binding.item_index)
        ):
            return "wrong", None, "invalid_ranked_binding_types_or_metadata"
        ref = _independent_ranked_reference(body, task["value"])
        if ref is None:
            return "unverified", None, "independent_parser_could_not_verify_ranked_item"
        if (
            res.binding.series_kind != ref["series_kind"]
            or res.binding.root_index != ref["root_index"]
            or res.binding.series_length != ref["series_length"]
            or res.binding.observed_ordinal != ref["ordinal"]
            or res.binding.item_index != ref["item_index"]
        ):
            return "wrong", ref, "ranked_binding_coordinates_length_or_kind_mismatch"
        if res.answer != ref["answer"] or res.binding.answer != ref["answer"]:
            return "wrong", ref, f"answer_mismatch: got={res.answer!r} expected={ref['answer']!r}"
        return "correct", ref, None

    return "unverified", None, f"unknown_task_kind:{task['kind']}"


def _deserialize_worker_response(data: dict[str, Any]) -> tuple[NativeLookupResult, dict[str, Any] | None]:
    trace = LookupTrace(**data["trace"])
    binding_raw = data.get("binding")
    btype = data.get("binding_type")
    binding: TableBinding | RankedBinding | None = None
    if binding_raw is not None:
        if btype == "TableBinding":
            bcopy = dict(binding_raw)
            bcopy["headers"] = tuple(bcopy["headers"])
            binding = TableBinding(**bcopy)
        elif btype == "RankedBinding":
            binding = RankedBinding(**binding_raw)
    res = NativeLookupResult(
        status=data["status"],
        answer=data["answer"],
        binding=binding,
        reason=data["reason"],
        trace=trace,
    )
    cap_raw = data.get("captured")
    captured = None
    if cap_raw is not None:
        body = base64.b64decode(cap_raw["body_b64"]) if cap_raw.get("body_b64") else b""
        captured = {
            "url": cap_raw.get("url"),
            "response_url": cap_raw.get("response_url"),
            "final_url": cap_raw.get("final_url"),
            "http_status": cap_raw.get("http_status"),
            "mime": cap_raw.get("mime"),
            "redirected": cap_raw.get("redirected"),
            "headers": cap_raw.get("headers"),
            "stylesheets": cap_raw.get("stylesheets"),
            "body": body,
        }
    return res, captured


class _IsolatedWorkerClient:
    """Host-owned subprocess running the candidate with stripped API credentials and startup import blocker."""

    def __init__(self) -> None:
        env = {k: v for k, v in os.environ.items() if k not in _STRIPPED_ENV_KEYS}
        worker_script = Path(__file__).with_name("native_lookup_worker.py")
        self.proc = subprocess.Popen(
            [sys.executable, str(worker_script)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=env,
        )

    def run_one(
        self,
        goal: str,
        *,
        timeout_s: float,
        allow_volatile_one_shot: bool,
        allow_local: bool = False,
    ) -> tuple[NativeLookupResult, dict[str, Any] | None, dict[str, Any]]:
        assert self.proc.stdin is not None and self.proc.stdout is not None
        payload = json.dumps({
            "goal": goal,
            "timeout_s": timeout_s,
            "allow_volatile_one_shot": allow_volatile_one_shot,
            "allow_local": allow_local,
        })
        self.proc.stdin.write(payload + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            err = self.proc.stderr.read() if self.proc.stderr else ""
            raise RuntimeError(f"isolated_worker_terminated:{err.strip()[:400]}")
        data = json.loads(line)
        res, captured = _deserialize_worker_response(data)
        return res, captured, data.get("worker_guards", {})

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            self.proc.wait(timeout=10)
        except Exception:
            self.proc.kill()


def _percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    k = max(0, min(len(s) - 1, math.ceil(p * len(s)) - 1))
    return round(s[k], 2)


def _summarize_records(records: list[dict[str, Any]]) -> dict[str, Any]:
    pos = [r for r in records if not r["expect_abstain"]]
    ctrl = [r for r in records if r["expect_abstain"]]
    domain_hits: dict[str, list[int]] = defaultdict(list)
    for r in pos:
        domain_hits[r["domain"]].append(1 if r["outcome"] == "correct" else 0)

    pos_correct = sum(1 for r in pos if r["outcome"] == "correct")
    pos_wrong = sum(1 for r in pos if r["outcome"] == "wrong")
    pos_unverified = sum(1 for r in pos if r["outcome"] == "unverified")
    pos_abstained = sum(1 for r in pos if r["outcome"] == "abstained")
    pos_err = sum(1 for r in pos if r["outcome"] == "runtime_error")
    ctrl_ok = sum(1 for r in ctrl if r["outcome"] == "control_abstained_ok")
    ctrl_other = sum(1 for r in ctrl if r["outcome"] == "control_abstained_other_reason")
    ctrl_fp = sum(1 for r in ctrl if r["outcome"] == "wrong")
    ctrl_err = sum(1 for r in ctrl if r["outcome"] == "runtime_error")

    domain_rates = {d: round(sum(v) / len(v), 4) for d, v in sorted(domain_hits.items())}
    macro_domain_acc = round(sum(domain_rates.values()) / len(domain_rates), 4) if domain_rates else 0.0
    pos_wall_ms = [r["host_elapsed_ms"] for r in pos]
    wall_ms = [r["host_elapsed_ms"] for r in records]

    return {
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
        "control_abstained_other_reason": ctrl_other,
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
    }


def run_suite(
    suite_name: str,
    tasks: list[dict[str, Any]],
    manifest_sha256: str,
    *,
    strict_default_volatility: bool = False,
    timeout_s: float = 15.0,
    evidence_dir: Path | None = None,
    isolated_worker: bool = True,
) -> dict[str, Any]:
    started_utc = datetime.now(timezone.utc).isoformat()
    records: list[dict[str, Any]] = []

    if evidence_dir is not None:
        evidence_dir.mkdir(parents=True, exist_ok=True)

    worker = _IsolatedWorkerClient() if isolated_worker else None
    try:
        with _enforce_zero_llm_runtime():
            for task in tasks:
                goal = _build_goal(task)
                allow_one_shot = (
                    False if strict_default_volatility else bool(task.get("allow_volatile_one_shot", False))
                )
                t0 = time.monotonic()
                worker_guards: dict[str, Any] = {}
                if worker is not None:
                    res, captured, worker_guards = worker.run_one(
                        goal, timeout_s=timeout_s, allow_volatile_one_shot=allow_one_shot,
                    )
                else:
                    from atlas.compass.native_lookup import native_lookup

                    captured_list: list[dict[str, Any]] = []
                    res = native_lookup(
                        goal,
                        timeout_s=timeout_s,
                        allow_volatile_one_shot=allow_one_shot,
                        document_observer=captured_list.append,
                    )
                    captured = captured_list[0] if captured_list else None
                host_elapsed_ms = round((time.monotonic() - t0) * 1000, 2)

                doc_sha256 = (
                    hashlib.sha256(captured["body"]).hexdigest()
                    if captured and captured.get("body")
                    else None
                )
                evidence_html_path: str | None = None
                if evidence_dir is not None and captured is not None:
                    safe_id = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in task["id"])
                    html_file = evidence_dir / f"{safe_id}.html"
                    meta_file = evidence_dir / f"{safe_id}.meta.json"
                    if captured.get("body"):
                        html_file.write_bytes(captured["body"])
                        evidence_html_path = str(html_file)
                    meta_file.write_text(
                        json.dumps(
                            {
                                "task_id": task["id"],
                                "url": captured.get("url"),
                                "response_url": captured.get("response_url"),
                                "final_url": captured.get("final_url"),
                                "http_status": captured.get("http_status"),
                                "mime": captured.get("mime"),
                                "redirected": captured.get("redirected"),
                                "document_sha256": doc_sha256,
                                "headers": captured.get("headers"),
                                "stylesheets": captured.get("stylesheets"),
                            },
                            indent=2,
                        ),
                        encoding="utf-8",
                    )

                outcome, ref, note = _grade_task(task, res, captured)

                records.append({
                    "id": task["id"],
                    "domain": task["domain"],
                    "url": task["url"],
                    "kind": task["kind"],
                    "expect_abstain": bool(task.get("expect_abstain", False)),
                    "expected_reasons": task.get("expected_reasons"),
                    "allow_volatile_one_shot": allow_one_shot,
                    "goal": goal,
                    "outcome": outcome,
                    "audit_note": note,
                    "status": res.status,
                    "answer": res.answer,
                    "reason": res.reason,
                    "host_elapsed_ms": host_elapsed_ms,
                    "document_sha256": doc_sha256,
                    "evidence_html_path": evidence_html_path,
                    "binding": dataclasses.asdict(res.binding) if res.binding is not None else None,
                    "trace": dataclasses.asdict(res.trace),
                    "independent_reference": ref,
                    "stylesheets": captured.get("stylesheets") if captured else None,
                    "worker_guards": worker_guards or None,
                })
    finally:
        if worker is not None:
            worker.close()

    all_worker_guarded = bool(records) and all(
        isinstance(r.get("worker_guards"), dict)
        and r["worker_guards"].get("credentials_stripped") is True
        and r["worker_guards"].get("pre_import_blocker_active") is True
        and r["worker_guards"].get("forbidden_modules_loaded") == []
        for r in records
    )
    return {
        "grader_version": GRADER_VERSION,
        "suite": suite_name,
        "started_utc": started_utc,
        "finished_utc": datetime.now(timezone.utc).isoformat(),
        "manifest_sha256": manifest_sha256,
        "strict_default_volatility": strict_default_volatility,
        "evidence_dir": str(evidence_dir) if evidence_dir is not None else None,
        "anti_cheat_invariants": {
            "isolated_subprocess_worker": isolated_worker and all_worker_guarded,
            "worker_credentials_stripped": all_worker_guarded,
            "startup_pre_import_llm_blocker": all_worker_guarded,
            "all_records_verified_guarded": all_worker_guarded,
            "blocked_modules": sorted(_FORBIDDEN_MODEL_MODULES),
            "abstentions_count_as_failure": True,
            "graded_on_exact_captured_response": True,
            "evidence_bodies_retained": evidence_dir is not None,
        },
        "summary": _summarize_records(records),
        "records": records,
    }


def regrade_retained_report(report_path: Path, manifest_path: Path) -> dict[str, Any]:
    """Strict offline versioned regrade over an untouched historical report + its retained HTML evidence.

    Requires and verifies manifest and retained document SHA-256 digests, grades negative-control
    false positives before missing-coordinate checks, and NEVER manufactures missing candidate
    binding coordinates from the independent reference parser.
    """
    orig = json.loads(report_path.read_text(encoding="utf-8"))
    manifest_raw = manifest_path.read_bytes()
    actual_manifest_sha = hashlib.sha256(manifest_raw).hexdigest()
    expected_manifest_sha = orig.get("manifest_sha256")
    if not isinstance(expected_manifest_sha, str) or not expected_manifest_sha:
        raise ValueError("Report is missing required manifest_sha256 digest")
    if actual_manifest_sha != expected_manifest_sha:
        raise ValueError(f"Manifest SHA-256 mismatch: expected {expected_manifest_sha}, got {actual_manifest_sha}")
    manifest = json.loads(manifest_raw.decode("utf-8"))
    task_by_id = {t["id"]: t for t in manifest["tasks"]}
    ev_dir = Path(orig["evidence_dir"]) if orig.get("evidence_dir") else None

    new_records: list[dict[str, Any]] = []
    for rec in orig["records"]:
        task = task_by_id[rec["id"]]
        safe_id = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in rec["id"])
        captured = None
        rec_sha = rec.get("document_sha256")
        meta_f = (ev_dir / f"{safe_id}.meta.json") if ev_dir is not None else None
        html_f = (ev_dir / f"{safe_id}.html") if ev_dir is not None else None
        raw_html = html_f.read_bytes() if (html_f is not None and html_f.exists()) else b""
        meta = json.loads(meta_f.read_text(encoding="utf-8")) if (meta_f is not None and meta_f.exists()) else None

        # Always verify retained document integrity independently of metadata presence!
        if raw_html:
            if not isinstance(rec_sha, str) or not rec_sha:
                raise ValueError(f"Record {rec['id']} has retained HTML but is missing document_sha256")
            if meta is not None:
                meta_sha = meta.get("document_sha256")
                if isinstance(meta_sha, str) and meta_sha and meta_sha != rec_sha:
                    raise ValueError(f"Meta/record document_sha256 mismatch for {rec['id']}")
            actual_doc_sha = hashlib.sha256(raw_html).hexdigest()
            if actual_doc_sha != rec_sha:
                raise ValueError(
                    f"Retained document SHA-256 mismatch for {rec['id']}: "
                    f"expected {rec_sha}, got {actual_doc_sha}"
                )
        elif isinstance(rec_sha, str) and rec_sha:
            raise ValueError(f"Record {rec['id']} specifies document_sha256 but retained HTML is missing")

        if meta is not None:
            meta["body"] = raw_html
            captured = meta

        # Strictly grade ONLY the binding fields actually recorded by the candidate.
        trace = LookupTrace(**rec["trace"])
        b_raw = rec.get("binding")
        missing_coord: str | None = None
        binding: TableBinding | RankedBinding | None = None
        if b_raw is not None:
            bcopy = dict(b_raw)
            if bcopy.get("structure") == "html_table":
                if "table_index" not in bcopy:
                    missing_coord = "missing_v4_binding_coordinate:table_index"
                else:
                    bcopy["headers"] = tuple(bcopy["headers"])
                    binding = TableBinding(**bcopy)
            elif bcopy.get("structure") == "ranked_list":
                if "root_index" not in bcopy:
                    missing_coord = "missing_v4_binding_coordinate:root_index"
                else:
                    binding = RankedBinding(**bcopy)

        # Negative controls answering are ALWAYS false positives ("wrong"), even if coordinates are missing.
        if task.get("expect_abstain") and rec["status"] == "answer":
            outcome = "wrong"
            note = "false_positive_on_negative_control"
            ref = None
        elif missing_coord is not None and rec["status"] == "answer":
            outcome = "unverified"
            note = missing_coord
            ref = None
            if captured and captured.get("body"):
                if task["kind"] == "html_table":
                    ref = _independent_table_reference(captured["body"], task["key"], task["value"], task["field"])
                elif task["kind"] == "ranked_list":
                    ref = _independent_ranked_reference(captured["body"], task["value"])
        else:
            res = NativeLookupResult(
                status=rec["status"], answer=rec["answer"], binding=binding, reason=rec["reason"], trace=trace,
            )
            outcome, ref, note = _grade_task(task, res, captured)

        updated = dict(rec)
        # Always derive control classification from the verified manifest, never a stale record flag.
        updated["expect_abstain"] = bool(task.get("expect_abstain", False))
        updated["expected_reasons"] = task.get("expected_reasons")
        updated["original_outcome"] = rec["outcome"]
        updated["outcome"] = outcome
        updated["audit_note"] = note
        updated["independent_reference"] = ref
        new_records.append(updated)

    return {
        "grader_version": GRADER_VERSION,
        "regraded_from": str(report_path),
        "regraded_utc": datetime.now(timezone.utc).isoformat(),
        "suite": orig["suite"],
        "manifest_sha256": actual_manifest_sha,
        "evidence_dir": orig.get("evidence_dir"),
        "summary": _summarize_records(new_records),
        "records": new_records,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Independent host-side benchmark for Compass native_lookup (v4).")
    parser.add_argument("--suite", choices=["dev6", "fresh_v1", "manifest"])
    parser.add_argument("--manifest", type=Path, default=Path(__file__).with_name("fresh_native_panel_v1.json"))
    parser.add_argument("--regrade-report", type=Path, default=None)
    parser.add_argument("--strict-default-volatility", action="store_true")
    parser.add_argument("--in-process", action="store_true", help="Disable subprocess worker (dev debugging only).")
    parser.add_argument("--timeout", type=float, default=15.0)
    parser.add_argument("--evidence-dir", type=Path, default=None)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    if args.regrade_report is not None:
        report = regrade_retained_report(args.regrade_report, args.manifest)
    else:
        if not args.suite:
            parser.error("--suite is required unless --regrade-report is set")
        if args.suite == "dev6":
            raw = json.dumps(DEV6_TASKS, sort_keys=True).encode("utf-8")
            tasks = DEV6_TASKS
            sha = hashlib.sha256(raw).hexdigest()
            suite_label = "dev6"
        else:
            raw = args.manifest.read_bytes()
            sha = hashlib.sha256(raw).hexdigest()
            data = json.loads(raw.decode("utf-8"))
            tasks = data["tasks"]
            suite_label = str(data.get("panel_id") or args.suite)

        report = run_suite(
            suite_label,
            tasks,
            sha,
            strict_default_volatility=args.strict_default_volatility,
            timeout_s=args.timeout,
            evidence_dir=args.evidence_dir,
            isolated_worker=not args.in_process,
        )

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report["summary"], indent=2))


if __name__ == "__main__":
    main()
