"""Deterministic triggers for the two-stage leaf verifier (cheap verifier first, strong verifier on doubt).

Ported from atlas/tools/verifier_stress.py (8 Dec 2026 stress test, atlas/eval/results/verifier_stress_20261208):
Luna-low alone false-accepted 7/81 wrong answers; Luna-low escalated to Sol-low on these triggers had 0/81
observed false accepts at ~11% of Sol-only cost. A cheap verifier's PASS is only trusted when none fires.
"""
from __future__ import annotations

import re
from typing import Any

_DATE_RE = re.compile(
    r"(?:\b\d{4}-\d{2}-\d{2}(?:\s+\d{2}:\d{2}(?::\d{2})?)?\b"
    r"|\b\d{4}-[A-Za-z]{3}-\d{2}(?:\s+\d{2}:\d{2}(?::\d{2})?)?\b"
    r"|\b\d{1,2}-[A-Za-z]{3}-\d{4}(?:\s+\d{2}:\d{2}(?::\d{2})?)?\b"
    r"|\b\d{1,2}\s+[A-Za-z]+\s+\d{4}\b"
    r"|\b[A-Za-z]+\s+\d{1,2}(?:st|nd|rd|th)?,\s+\d{4}\b"
    r"|\b\d{1,2}/\d{1,2}/\d{2,4}\b)"
)
_FILENAME_RE = re.compile(r"^[^\s/<>]+\.(?:tar(?:\.(?:gz|bz2|xz|zst|z))?|tgz|zip|gz|bz2|xz)$", re.I)


def _flatten_scalars(value: Any, path: tuple = ()) -> list[tuple[tuple, Any]]:
    if isinstance(value, dict):
        return [item for key, child in value.items() for item in _flatten_scalars(child, path + (key,))]
    if isinstance(value, list):
        return [item for i, child in enumerate(value) for item in _flatten_scalars(child, path + (i,))]
    if isinstance(value, (str, int, float)) and not isinstance(value, bool) and value != "":
        return [(path, value)]
    return []


def _key_role(key: Any) -> str | None:
    text = str(key).casefold()
    if "filename" in text or text in {"file", "file_name", "name"} or text.endswith("_name"):
        return "filename"
    if "date" in text or "modified" in text:
        return "date"
    if "size" in text or "byte" in text:
        return "size"
    return None


def _coverage_gap(answer: Any, text: str) -> list[str]:
    return [f"{'/'.join(map(str, path))} not verbatim on page"
            for path, value in _flatten_scalars(answer) if str(value) not in text]


def _record_association(answer: Any, text: str) -> list[str]:
    warnings = []
    records = answer if isinstance(answer, list) else [answer] if isinstance(answer, dict) else []
    lines = text.splitlines()
    for ri, record in enumerate(records[:12]):
        if not isinstance(record, dict):
            continue
        filename_key = next((k for k in record if _key_role(k) == "filename"), None)
        if not filename_key:
            continue
        filename = str(record.get(filename_key) or "")
        if filename and not _FILENAME_RE.fullmatch(filename):
            continue
        matching = [line for line in lines if filename and filename in line]
        if not matching:
            warnings.append(f"record {ri}: filename not found verbatim")
            continue
        check_keys = [k for k in record if _key_role(k) in {"date", "size"}]
        if len(check_keys) > 2 and not isinstance(answer, list):
            continue
        for key in check_keys:
            value = str(record.get(key) or "")
            if value and not any(value in line for line in matching):
                warnings.append(f"record {ri}: {key} not on filename line")
    return warnings


def _keyed_version_dates(answer: Any, text: str) -> list[str]:
    warnings = []
    lines = text.splitlines()
    for path, value in _flatten_scalars(answer):
        key = str(path[-1]) if path else ""
        if not _DATE_RE.fullmatch(str(value)):
            continue
        m = re.search(r"(\d+(?:_\d+)+)", key)
        if not m:
            continue
        version = m.group(1).replace("_", ".")
        pattern = re.compile(r"(?<![\d.])" + re.escape(version) + r"(?!\d|\.\d)")
        matching = [line for line in lines if pattern.search(line)]
        if not matching:
            warnings.append(f"{key} ({version}): keyed version not found")
        elif not any(str(value) in line for line in matching):
            warnings.append(f"{key} ({version}): date not on keyed version line")
    return warnings


def escalation_reasons(answer: Any, page_text: str) -> list[str]:
    """Why a cheap verifier's PASS must be re-checked by the strong verifier (empty list: trust it)."""
    text = str(page_text or "")
    return _coverage_gap(answer, text) + _record_association(answer, text) + _keyed_version_dates(answer, text)
