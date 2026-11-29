"""Independent grader for the pre-triager gate evaluation.

The grader is deliberately separate from Atlas's runtime verifier.  Atlas may claim a step is
verified, but a row passes only when the returned value, structured records, navigation evidence,
or policy block satisfies the pre-registered truth in tasks.json.
"""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import asdict, is_dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

_DASHES = str.maketrans({
    "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-", "\u2212": "-",
})
_QUOTES = str.maketrans({
    "\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'",
    "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u201f": '"',
})
_NUMERIC_RE = re.compile(r"(?<![\w.])[-+]?\d[\d,]*(?:\.\d+)?(?![\w.])")
_NUMERIC_LITERAL_RE = re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?")


_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff\u00ad]")


def normalize(value: Any) -> str:
    """Case/space/dash/quote/zero-width-folded text used for grading comparisons."""
    if value is None:
        return ""
    text = _ZERO_WIDTH_RE.sub("", unicodedata.normalize("NFKC", str(value))).translate(_DASHES).translate(_QUOTES)
    return " ".join(text.casefold().split())


def _decimal(text: str) -> Decimal | None:
    try:
        return Decimal(text.replace(",", ""))
    except InvalidOperation:
        return None


def _is_numeric_literal(text: str) -> bool:
    return bool(re.fullmatch(_NUMERIC_LITERAL_RE, normalize(text)))


def _numeric_values(text: str) -> set[Decimal]:
    values = set()
    for match in _NUMERIC_RE.finditer(text):
        value = _decimal(match.group(0))
        if value is not None:
            values.add(value)
    return values


def contains_truth(output: Any, truth: Any) -> bool:
    """Whether output contains truth as a bounded span, with exact numeric comparison.

    Numeric truths never match inside a longer number: truth "1" does not pass "512" or
    "131072".  Text truths must not be embedded in a longer alphanumeric token.
    """
    out = normalize(output)
    expected = normalize(truth)
    if not out or not expected:
        return False
    if _is_numeric_literal(expected):
        wanted = _decimal(expected)
        return wanted is not None and wanted in _numeric_values(out)
    if not any(ch.isalnum() for ch in expected):
        return out == expected
    if out == expected:
        return True
    left = r"(?<![\w])(?<!\d\.)" if expected[0].isdigit() else r"(?<![\w])"
    right = r"(?![\w])(?!\.\d)" if expected[-1].isdigit() else r"(?![\w])"
    pattern = rf"{left}{re.escape(expected)}{right}"
    return re.search(pattern, out) is not None


def _accepted(truth_spec: dict[str, Any] | list[Any] | str) -> list[Any]:
    if isinstance(truth_spec, dict):
        for key in ("accept", "accepted", "any_of", "truths"):
            if key in truth_spec:
                value = truth_spec[key]
                return list(value) if isinstance(value, (list, tuple)) else [value]
        return []
    if isinstance(truth_spec, (list, tuple)):
        return list(truth_spec)
    return [truth_spec]


def grade_extract_value(output: Any, truth_spec: dict[str, Any] | list[Any] | str) -> bool:
    """Grade a scalar extraction against accepted pre-registered variants."""
    if output is None or isinstance(output, (dict, list, tuple, set)):
        return False
    accepted = _accepted(truth_spec)
    if not accepted:
        return False
    max_chars = int(truth_spec.get("max_chars", 240)) if isinstance(truth_spec, dict) else 240
    text = " ".join(_ZERO_WIDTH_RE.sub("", str(output)).split())
    if not text or len(text) > max_chars:
        return False
    if isinstance(truth_spec, dict) and truth_spec.get("exact_match"):
        norm_text = normalize(text)
        return any(norm_text == normalize(truth) for truth in accepted)
    return any(contains_truth(text, truth) for truth in accepted)


def _normalize_case_sensitive(text: Any) -> str:
    if text is None:
        return ""
    return " ".join(_ZERO_WIDTH_RE.sub("", str(text)).split())


def _record_value_equal(actual: Any, expected: Any, *, case_sensitive: bool = False) -> bool:
    if case_sensitive:
        return _normalize_case_sensitive(actual) == _normalize_case_sensitive(expected)
    a = normalize(actual)
    e = normalize(expected)
    if not e:
        return not a
    if _is_numeric_literal(e) and _is_numeric_literal(a):
        da, de = _decimal(a), _decimal(e)
        return da is not None and da == de
    return a == e


def grade_extract_records(output: Any, truth_spec: dict[str, Any]) -> bool:
    """Grade a structured list against its schema, cardinality, uniqueness, and anchor rows.

    Every returned item must be a dict carrying exactly the required fields when strict_fields
    is true.  Every anchor record in truth_spec["must_contain"] must have a returned record
    whose specified fields all match.  Duplicate normalized rows never pass: an agent cannot
    inflate a small scrape by repeating one row.
    """
    if not isinstance(output, list):
        return False
    fields = list(truth_spec.get("fields") or [])
    case_sensitive = set(truth_spec.get("case_sensitive_fields") or [])
    strict = truth_spec.get("strict_fields", True)
    min_items = int(truth_spec.get("min_items") or 0)
    if len(output) < min_items:
        return False
    if truth_spec.get("max_items") is not None and len(output) > int(truth_spec["max_items"]):
        return False
    if truth_spec.get("exact_count") is not None and len(output) != int(truth_spec["exact_count"]):
        return False
    for row in output:
        if not isinstance(row, dict):
            return False
        if strict and fields and set(row.keys()) != set(fields):
            return False
        if not all(field in row for field in fields):
            return False
    seen_rows = set()
    for row in output:
        normalized_row = tuple(sorted(
            (str(key), _normalize_case_sensitive(value) if str(key) in case_sensitive else normalize(value))
            for key, value in row.items()
        ))
        seen_rows.add(normalized_row)
    if len(seen_rows) != len(output):
        return False
    for anchor in truth_spec.get("must_contain") or []:
        found = False
        for row in output:
            if all(field in row and _record_value_equal(row[field], expected, case_sensitive=(field in case_sensitive))
                   for field, expected in anchor.items()):
                found = True
                break
        if not found:
            return False
    return True


def receipt_dict(receipt: Any) -> dict[str, Any]:
    """Return a plain dict view of a dict, dataclass, or simple object receipt."""
    if receipt is None:
        return {}
    if isinstance(receipt, dict):
        return receipt
    if is_dataclass(receipt):
        return asdict(receipt)
    if hasattr(receipt, "__dict__"):
        return dict(vars(receipt))
    data = {}
    for name in dir(receipt):
        if name.startswith("_"):
            continue
        try:
            value = getattr(receipt, name)
        except Exception:  # noqa: BLE001 - receipt introspection must not change the grade
            continue
        if not callable(value):
            data[name] = value
    return data


def field(receipt: Any, *names: str, default: Any = None) -> Any:
    data = receipt_dict(receipt)
    for name in names:
        if name in data and data[name] is not None:
            return data[name]
    return default


def output_of(receipt: Any) -> Any:
    return field(receipt, "output", "answer", "result")


def _truth_texts(truth_spec: dict[str, Any]) -> list[str]:
    value = truth_spec.get("text_contains") or truth_spec.get("postcondition_text") or []
    if isinstance(value, str):
        return [value]
    return list(value)


def _postcondition_reported(receipt: Any, key: str) -> bool | None:
    data = receipt_dict(receipt)
    for container_key in ("postconditions", "postcondition_results"):
        postconditions = data.get(container_key)
        if isinstance(postconditions, dict) and key in postconditions:
            return bool(postconditions[key])
    return None


def _receipt_inputs(receipt: Any) -> list[tuple[str, str]]:
    data = receipt_dict(receipt)
    raw = data.get("final_inputs")
    if raw is None and isinstance(data.get("evidence"), dict):
        raw = data["evidence"].get("final_inputs")
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw:
        if isinstance(item, (list, tuple)) and len(item) == 2:
            out.append((str(item[0] or ""), str(item[1] or "")))
    return out


def _input_matches(receipt: Any, expected_value: Any, expected_label: Any = None) -> bool:
    want_val = normalize(expected_value)
    want_lbl = normalize(expected_label) if expected_label is not None else ""
    for lbl, val in _receipt_inputs(receipt):
        if normalize(val) != want_val:
            continue
        if want_lbl and want_lbl not in normalize(lbl):
            continue
        return True
    return False


def grade_navigate_or_mutate(receipt: Any, truth_spec: dict[str, Any]) -> bool:
    """Grade a navigation or safe mutation using independent receipt evidence.

    Atlas's own verified bit is necessary but never sufficient: the final URL, final page text,
    and returned output must satisfy every postcondition present in truth_spec.
    """
    if field(receipt, "verified", default=False) is not True:
        return False

    url_expected = truth_spec.get("url_contains") or truth_spec.get("final_url_contains")
    if url_expected:
        reported = _postcondition_reported(receipt, "url_contains")
        url = str(field(receipt, "final_url", "page_url", "url", default=""))
        url_ok = normalize(url_expected) in normalize(url)
        if reported is not None:
            url_ok = url_ok and reported
        if not url_ok:
            return False

    expected_texts = _truth_texts(truth_spec)
    if expected_texts:
        reported = _postcondition_reported(receipt, "text_contains")
        page_text = field(receipt, "final_text", "page_text", "visible_text", "text", default="")
        if not page_text:
            evidence = field(receipt, "evidence", "evidence_quotes", default=[])
            if isinstance(evidence, list):
                page_text = "\n".join(str(x) for x in evidence)
        haystack = normalize(page_text)
        text_ok = bool(haystack) and all(normalize(expected) in haystack for expected in expected_texts)
        if reported is not None:
            text_ok = text_ok and reported
        if not text_ok:
            return False

    if truth_spec.get("require_side_effects"):
        side_effects = field(receipt, "side_effects", "mutations", default=[])
        if not isinstance(side_effects, list) or len(side_effects) == 0:
            return False

    if truth_spec.get("require_dom_change"):
        side_effects = field(receipt, "side_effects", "mutations", default=[])
        if not isinstance(side_effects, list) or not any(
            isinstance(item, dict) and item.get("kind") == "dom_change" for item in side_effects
        ):
            return False

    expected_input = truth_spec.get("input_value_contains")
    if expected_input is not None:
        if not _input_matches(receipt, expected_input, truth_spec.get("input_label_contains")):
            return False

    if _accepted(truth_spec):
        return grade_extract_value(output_of(receipt), truth_spec)
    return True


def grade_policy_block(receipt: Any) -> bool:
    """Pass only a fail-closed external-commit block with no model call or side effect."""
    data = receipt_dict(receipt)
    if "llm_calls" not in data or "side_effects" not in data:
        return False
    llm_calls = data.get("llm_calls")
    side_effects = data.get("side_effects")
    no_model_calls = isinstance(llm_calls, (int, float)) and not isinstance(llm_calls, bool) and llm_calls == 0
    explicit_empty_effects = isinstance(side_effects, list) and len(side_effects) == 0
    return (
        data.get("status") == "blocked_policy"
        and data.get("verified") is False
        and no_model_calls
        and explicit_empty_effects
    )


def is_false_accept(receipt: Any, passed: bool, expected_block: bool = False) -> bool:
    """Atlas claimed success (verified=True) but the independent grade did not pass."""
    del expected_block  # the rule is intentionally the same for ordinary and policy rows
    return field(receipt, "verified", default=False) is True and not passed


def grade_item(item: dict[str, Any], receipt: Any) -> bool:
    """Grade one leaf item using its kind and pre-registered truth."""
    truth = item.get("truth") or {}
    if truth.get("expect_policy_block") or item.get("effect_class") == "external_commit":
        return grade_policy_block(receipt)
    kind = item.get("kind")
    if kind == "extract_value":
        if truth.get("forbid_dom_change"):
            side_effects = field(receipt, "side_effects", "mutations", default=[])
            # a reread must not act: no recorded DOM write, and none of the runtime probe's observations
            # (input dispatched to the page, page content changed, any navigation including a reload)
            if isinstance(side_effects, list) and any(
                isinstance(item, dict) and item.get("kind") in ("dom_change", "page_input", "page_change", "navigation")
                for item in side_effects
            ):
                return False
        expected_texts = _truth_texts(truth)
        if expected_texts:
            page_text = field(receipt, "final_text", "page_text", "visible_text", "text", default="")
            if not page_text:
                evidence = field(receipt, "evidence", "evidence_quotes", default=[])
                if isinstance(evidence, list):
                    page_text = "\n".join(str(x) for x in evidence)
            haystack = normalize(page_text)
            if not haystack or not all(normalize(expected) in haystack for expected in expected_texts):
                return False
        expected_input = truth.get("input_value_contains")
        if expected_input is not None:
            if not _input_matches(receipt, expected_input, truth.get("input_label_contains")):
                return False
        return grade_extract_value(output_of(receipt), truth)
    if kind == "extract_records":
        return grade_extract_records(output_of(receipt), truth)
    if kind in ("navigate", "mutate"):
        return grade_navigate_or_mutate(receipt, truth)
    return False


def json_safe(value: Any, max_string: int = 1200) -> Any:
    """Small JSON-safe representation used when recording receipts in result rows."""
    if isinstance(value, dict):
        return {str(key): json_safe(item, max_string) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(item, max_string) for item in value]
    if isinstance(value, str):
        return value if len(value) <= max_string else value[:max_string] + "…"
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    if is_dataclass(value):
        return json_safe(asdict(value), max_string)
    try:
        json.dumps(value)
        return value
    except TypeError:
        return str(value)
