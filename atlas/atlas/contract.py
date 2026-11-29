"""Typed step contracts, execution receipts, and deterministic leaf-run policy checks."""
from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field, fields as dataclass_fields
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

SCHEMA_VERSION = 1
TASK_KINDS = ("extract_value", "extract_records", "navigate", "mutate")
EFFECT_CLASSES = ("read_only", "session_write", "external_commit")
RECEIPT_STATUSES = ("ok", "failed", "abstained", "blocked_policy", "external", "needs_sign_in")
MAX_RECORDS = 100
MAX_RECORD_FIELDS = 12

_OUTPUT_TYPES = ("str", "dict", "records", "none")
_READ_METHODS = {"GET", "HEAD", "OPTIONS"}
POLICY_REFUSAL = "POLICY_BLOCKED: external_commit requires explicit approved_commit=True"


def normalize_task_kind(value: str | None) -> str:
    """Canonical task kind, defaulting to the single-value extraction kind."""
    if value is None:
        return "extract_value"
    if not isinstance(value, str):
        raise ValueError(f"unknown task_kind {value!r}")
    kind = value.strip().casefold()
    if not kind:
        return "extract_value"
    if kind not in TASK_KINDS:
        raise ValueError(f"unknown task_kind {value!r}")
    return kind


def normalize_effect_class(value: str | None, task_kind: str = "extract_value") -> str:
    """Canonical side-effect class; mutations default to session writes."""
    kind = normalize_task_kind(task_kind)
    if value is None:
        return "session_write" if kind == "mutate" else "read_only"
    if not isinstance(value, str):
        raise ValueError(f"unknown effect_class {value!r}")
    effect = value.strip().casefold()
    if not effect:
        return "session_write" if kind == "mutate" else "read_only"
    if effect not in EFFECT_CLASSES:
        raise ValueError(f"unknown effect_class {value!r}")
    return effect


_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff\u00ad]")


def fold_text(s: Any) -> str:
    """Whitespace, zero-width break, dash-sign, and case folding shared by contract grounding checks."""
    text = "" if s is None else _ZERO_WIDTH_RE.sub("", str(s))
    return " ".join(text.replace("\u2212", "-").replace("\u2013", "-").split()).casefold()


@dataclass
class StepSpec:
    task: str
    site: str | None = None
    start_url: str | None = None
    id: str = ""
    task_kind: str = "extract_value"
    effect_class: str = "read_only"
    output_schema: dict | None = None
    postcondition: dict | None = None
    session_id: str | None = None
    auth_state: str | None = None
    answer_format: str | None = None
    approved_commit: bool = False
    allow_mutation_retry: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.task, str):
            raise TypeError("task must be a string")
        self.task_kind = normalize_task_kind(self.task_kind)
        self.effect_class = normalize_effect_class(self.effect_class, self.task_kind)
        if self.output_schema is not None and not isinstance(self.output_schema, dict):
            raise TypeError("output_schema must be a dict or None")
        if self.postcondition is not None and not isinstance(self.postcondition, dict):
            raise TypeError("postcondition must be a dict or None")
        for name in ("approved_commit", "allow_mutation_retry"):
            value = getattr(self, name)
            if value is None:
                setattr(self, name, False)
            elif not isinstance(value, bool):
                raise TypeError(f"{name} must be a bool")

    @classmethod
    def from_task(cls, task: dict | "StepSpec") -> "StepSpec":
        """Build a typed spec from a legacy task dict, or return an existing spec."""
        if isinstance(task, cls):
            return task
        if not isinstance(task, dict):
            raise TypeError(f"task must be a dict or StepSpec, got {type(task).__name__}")
        if "task" not in task:
            raise ValueError("task dict requires a 'task' field")
        raw_kind = task.get("task_kind")
        if not raw_kind and isinstance(task.get("kind"), str) and task["kind"].strip().casefold() in TASK_KINDS:
            raw_kind = task["kind"]
        task_kind = normalize_task_kind(raw_kind)
        return cls(
            task=task["task"],
            site=task.get("site"),
            start_url=task.get("start_url"),
            id=task.get("id") or "",
            task_kind=task_kind,
            effect_class=normalize_effect_class(task.get("effect_class"), task_kind),
            output_schema=task.get("output_schema"),
            postcondition=task.get("postcondition"),
            session_id=task.get("session_id"),
            auth_state=task.get("auth_state"),
            answer_format=task.get("answer_format"),
            approved_commit=task.get("approved_commit", False),
            allow_mutation_retry=task.get("allow_mutation_retry", False),
        )

    def to_task_dict(self) -> dict:
        """Legacy solver-shaped task dict with the contract keys explicit."""
        return {
            "task": self.task,
            "site": self.site,
            "start_url": self.start_url,
            "id": self.id,
            "task_kind": self.task_kind,
            "effect_class": self.effect_class,
            "output_schema": dict(self.output_schema) if self.output_schema is not None else None,
            "postcondition": dict(self.postcondition) if self.postcondition is not None else None,
            "session_id": self.session_id,
            "auth_state": self.auth_state,
            "answer_format": self.answer_format,
            "approved_commit": self.approved_commit,
            "allow_mutation_retry": self.allow_mutation_retry,
        }

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ExecutionReceipt:
    schema_version: int = SCHEMA_VERSION
    task_id: str = ""
    site: str = ""
    task_kind: str = "extract_value"
    effect_class: str = "read_only"
    status: str = "abstained"
    verified: bool = False
    output: Any = None
    output_type: str = "none"
    final_url: str | None = None
    final_title: str | None = None
    final_text: str | None = None
    final_template: str | None = None
    mapped: bool = False
    session_id: str | None = None
    session_alive: bool = False
    side_effects: list[dict] = field(default_factory=list)
    # Playwright calls the step's scripts made outside the runtime's read-only allowlist, across every attempt,
    # minus opaque evaluate-style reads (inconclusive). Empty for a step that only read the page.
    script_actions: list[str] = field(default_factory=list)
    # evaluate-style calls (opaque page JS) kept apart: inconclusive, but auditable
    script_opaque_calls: list[str] = field(default_factory=list)
    evidence: dict = field(default_factory=dict)
    reuse_tier: str | None = None
    llm_calls: float = 0.0
    usd: float = 0.0
    latency_s: float = 0.0
    timing_s: dict = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    external: str | None = None

    def __post_init__(self) -> None:
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(f"unsupported receipt schema_version {self.schema_version!r}")
        self.task_kind = normalize_task_kind(self.task_kind)
        self.effect_class = normalize_effect_class(self.effect_class, self.task_kind)
        if self.status not in RECEIPT_STATUSES:
            raise ValueError(f"unknown receipt status {self.status!r}")
        if self.output_type not in _OUTPUT_TYPES:
            raise ValueError(f"unknown receipt output_type {self.output_type!r}")

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "ExecutionReceipt":
        if not isinstance(data, dict):
            raise TypeError(f"receipt data must be a dict, got {type(data).__name__}")
        names = {f.name for f in dataclass_fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in names})

    @property
    def ok(self) -> bool:
        return self.status == "ok" and self.verified


def check_policy(spec: StepSpec) -> str | None:
    """Fail-closed commit policy; None means the step may execute."""
    if spec.effect_class == "external_commit" and not spec.approved_commit:
        return POLICY_REFUSAL
    return None


def observed_side_effects(res: dict | None) -> list[dict]:
    """Normalize non-read HTTP requests and runtime-recorded mutations."""
    if not isinstance(res, dict):
        return []
    out: list[dict] = []
    # requests_all is the solver's log across every attempt; prefer it so a repaired attempt's write still counts
    log = res.get("requests_all") if isinstance(res.get("requests_all"), (list, tuple)) else res.get("requests")
    for req in log or []:
        method = url = None
        if isinstance(req, (list, tuple)) and len(req) >= 2:
            method, url = req[0], req[1]
        elif isinstance(req, dict):
            method, url = req.get("method"), req.get("url")
        if method is None or url is None:
            continue
        method_text = str(method).upper()
        if method_text not in _READ_METHODS:
            out.append({"kind": "http_write", "method": method_text, "url": str(url)})
    for mutation in res.get("mutations") or []:
        if isinstance(mutation, dict):
            out.append(dict(mutation))
    return out


# evaluate-style calls run opaque page JS: a reread may legitimately read the DOM that way, so they are
# inconclusive rather than proof of acting
_OPAQUE_READ_CALLS = frozenset({"evaluate", "evaluate_all", "evaluate_handle", "eval_on_selector",
                                "eval_on_selector_all", "wait_for_function"})


def _script_calls(res: dict | None) -> list[str]:
    if not isinstance(res, dict):
        return []
    return [str(c) for c in (res.get("script_calls_all") or res.get("script_calls") or []) if isinstance(c, str)]


def definite_script_actions(res: dict | None) -> list[str]:
    return [c for c in _script_calls(res) if c.rsplit(".", 1)[-1] not in _OPAQUE_READ_CALLS]


def opaque_script_calls(res: dict | None) -> list[str]:
    return [c for c in _script_calls(res) if c.rsplit(".", 1)[-1] in _OPAQUE_READ_CALLS]


def _text_list(value: Any) -> list[str] | None:
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)) and all(isinstance(item, str) for item in value):
        return list(value)
    return None


def _int_bound(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def check_postcondition(spec: StepSpec, res: dict) -> str | None:
    """First deterministic postcondition failure, or None when every check passes."""
    if not spec.postcondition:
        return None
    post = spec.postcondition
    final_url = str(res.get("final_url") or "")
    page_text = str(res.get("final_text") or "") + " " + str(res.get("full_text") or "")
    folded_page = fold_text(page_text)

    if "url_contains" in post:
        needle = post.get("url_contains")
        if not isinstance(needle, str):
            return "postcondition url_contains failed: value must be a string"
        if needle.casefold() not in final_url.casefold():
            return f"postcondition url_contains failed: {needle!r} not in final_url {final_url!r}"

    if "url_regex" in post:
        pattern = post.get("url_regex")
        if not isinstance(pattern, str):
            return "postcondition url_regex failed: value must be a string"
        try:
            matched = re.search(pattern, final_url) is not None
        except re.error as exc:
            return f"postcondition url_regex failed: invalid regex {pattern!r}: {exc}"
        if not matched:
            return f"postcondition url_regex failed: {pattern!r} does not match final_url {final_url!r}"

    if "text_contains" in post:
        needles = _text_list(post.get("text_contains"))
        if needles is None:
            return "postcondition text_contains failed: value must be a string or list of strings"
        for needle in needles:
            if fold_text(needle) not in folded_page:
                return f"postcondition text_contains failed: {needle!r} not in page text"

    if "not_text_contains" in post:
        needles = _text_list(post.get("not_text_contains"))
        if needles is None:
            return "postcondition not_text_contains failed: value must be a string or list of strings"
        for needle in needles:
            if fold_text(needle) in folded_page:
                return f"postcondition not_text_contains failed: {needle!r} appears in page text"

    answer = res.get("answer")
    if "min_items" in post:
        minimum = _int_bound(post.get("min_items"))
        if minimum is None:
            return "postcondition min_items failed: value must be an integer"
        if isinstance(answer, list) and len(answer) < minimum:
            return f"postcondition min_items failed: {len(answer)} items is fewer than {minimum}"

    if "max_items" in post:
        maximum = _int_bound(post.get("max_items"))
        if maximum is None:
            return "postcondition max_items failed: value must be an integer"
        if isinstance(answer, list) and len(answer) > maximum:
            return f"postcondition max_items failed: {len(answer)} items is more than {maximum}"

    if post.get("require_side_effect") and not observed_side_effects(res):
        return "postcondition require_side_effect failed: no side effect was observed"
    return None


def _canonical_href(href: str) -> str:
    """Canonical folded href form, treating a trailing path slash as incidental."""
    try:
        parts = urlsplit(href)
    except ValueError:
        return href[:-1] if len(href) > 1 and href.endswith("/") else href
    path = parts.path
    if path == "/" and (parts.scheme or parts.netloc):
        path = ""
    elif len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/") or "/"
    else:
        return href
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))


def normalize_hrefs(final_links: list | None, page_url: str | None = None, include_path: bool = True) -> set[str]:
    """Folded hrefs in absolute, page-resolved and optionally path/query forms, with slash normalization."""
    out: set[str] = set()
    for link in final_links or []:
        href = None
        if isinstance(link, str):
            href = link
        elif isinstance(link, (list, tuple)) and len(link) >= 2:
            href = link[1]
        elif isinstance(link, dict):
            href = link.get("href")
        if not isinstance(href, str) or not href.strip():
            continue
        folded = fold_text(href)
        candidates = [folded]
        if page_url:
            try:
                resolved = fold_text(urljoin(str(page_url), folded))
            except ValueError:
                resolved = ""
            if resolved and resolved not in candidates:
                candidates.append(resolved)
        for candidate in candidates:
            out.add(candidate)
            out.add(_canonical_href(candidate))
            try:
                parts = urlsplit(candidate)
            except ValueError:
                continue
            if include_path and parts.scheme in ("http", "https") and parts.netloc:
                path = parts.path or "/"
                path_query = urlunsplit(("", "", path, parts.query, ""))
                out.add(path_query)
                out.add(_canonical_href(path_query))
    return out


def _schema_bounds(schema: dict) -> tuple[int | None, int | None, str | None]:
    minimum = schema.get("min_items")
    maximum = schema.get("max_items")
    for name, value in (("min_items", minimum), ("max_items", maximum)):
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
            return None, None, f"schema {name} must be a non-negative integer"
    return minimum, maximum, None


def _schema_fields(schema: dict) -> tuple[list[str] | None, str | None]:
    if "fields" not in schema or schema.get("fields") is None:
        return None, None
    raw = schema.get("fields")
    if not isinstance(raw, (list, tuple)) or not raw:
        return None, "schema fields must be a non-empty list of field names"
    fields: list[str] = []
    for value in raw:
        if not isinstance(value, str) or not value.strip():
            return None, "schema fields must be non-empty strings"
        fields.append(value.strip())
    if len(set(fields)) != len(fields):
        return None, "schema fields contain duplicates"
    return fields, None


def schema_field_types(schema: dict | None) -> dict[str, str]:
    """Declared scalar types per record field.

    The triager's compact schema uses ``field_types`` (or ``types``); JSON-schema-shaped callers may use
    ``properties`` either at the top level or under ``items``. Unknown or malformed entries simply grant no
    type-based grounding exception.
    """
    if not isinstance(schema, dict):
        return {}
    out: dict[str, str] = {}

    def note(name: Any, value: Any, replace: bool = False) -> None:
        if isinstance(value, dict):
            value = value.get("type")
        if not isinstance(name, str) or not name.strip() or not isinstance(value, str):
            return
        name = name.strip()
        kind = value.strip().casefold()
        if kind in {"string", "number", "integer", "boolean"} and (replace or name not in out):
            out[name] = kind

    for key in ("field_types", "types"):
        raw = schema.get(key)
        if isinstance(raw, dict):
            for name, value in raw.items():
                note(name, value, replace=True)
    containers = [schema]
    if isinstance(schema.get("items"), dict):
        containers.append(schema["items"])
    for container in containers:
        properties = container.get("properties")
        if isinstance(properties, dict):
            for name, value in properties.items():
                note(name, value)
    return out


_NUMERIC_VALUE_RE = re.compile(
    r"^\s*(?:[$£€¥]|USD|GBP|EUR)?\s*"
    r"([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
    r"\s*(?:[$£€¥]|USD|GBP|EUR)?\s*$",
    re.IGNORECASE,
)
_NUMBER_TOKEN_RE = re.compile(r"(?<![\d.,])[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?![\d.,])")


def _parse_numeric_value(text: Any) -> tuple[Decimal, bool] | None:
    """(decimal value, has a decimal point) for a numeric string, ignoring currency and thousands separators."""
    if isinstance(text, bool) or not isinstance(text, (str, int, float)):
        return None
    match = _NUMERIC_VALUE_RE.fullmatch(str(text))
    if not match:
        return None
    digits = match.group(1)
    try:
        value = Decimal(digits.replace(",", ""))
    except InvalidOperation:
        return None
    return (value, "." in digits) if value.is_finite() else None


def _numeric_in_text(value: Decimal, text: str) -> bool:
    """True when a complete numeric token in text is the same quantity (never a substring of a longer number)."""
    for match in _NUMBER_TOKEN_RE.finditer(text):
        try:
            got = Decimal(match.group(0).replace(",", ""))
        except InvalidOperation:
            continue
        if got == value:
            return True
    return False


def _url_like(value: str) -> bool:
    value = value.strip()
    if not value or any(ch.isspace() for ch in value):
        return False
    if value.startswith(("http://", "https://", "/", "./", "../")):
        return True
    path = value.split("?", 1)[0].split("#", 1)[0]
    if re.search(r"\.(?:html?|php|aspx?|jsp|shtml|pdf)$", path):
        return True
    return "/" in value


def _url_value_forms(value: str, page_url: str | None) -> set[str]:
    if not _url_like(value):
        return set()
    absolute = value.startswith(("http://", "https://", "//"))
    return normalize_hrefs([["", value]], page_url, include_path=not absolute)


def coerce_records_schema_types(records: Any, schema: dict | None) -> Any:
    """Coerce grounded numeric strings in records to the schema's number/integer types, in place.

    Non-numeric strings, fractional values for integer fields, and values that cannot be represented as finite
    JSON numbers are left unchanged so the verifier still rejects the type mismatch.
    """
    types = schema_field_types(schema)
    if not isinstance(records, list) or not types:
        return records
    for record in records:
        if not isinstance(record, dict):
            continue
        for name, kind in types.items():
            if kind not in {"number", "integer"} or not isinstance(record.get(name), str):
                continue
            parsed = _parse_numeric_value(record[name])
            if parsed is None:
                continue
            value, has_decimal_point = parsed
            integral = value == value.to_integral_value()
            if kind == "integer" and not integral:
                continue
            if kind == "integer" or not has_decimal_point:
                record[name] = int(value)
                continue
            coerced = float(value)
            if math.isfinite(coerced):
                record[name] = coerced
    return records


def validate_records_grounding(records: Any, page_text_folded: str, final_links: list | None = None,
                               final_title_folded: str = "", download_vals: set[str] | None = None,
                               evidence_quotes: set[str] | None = None, schema: dict | None = None,
                               page_url: str | None = None, attribute_values: Any = None,
                               page_snapshots: Any = None, page_snapshots_truncated: bool = False) -> str | None:
    """Validate structured records and require every scalar field value to be grounded in captured page data.

    Final-page text remains the baseline. Link titles/ARIA labels/alts/input values are exact-match evidence,
    relative URLs resolve against the page whose links are being checked, numeric fields compare as complete
    numeric tokens, and untruncated snapshots cover earlier main-frame pages. Boolean values are the sole
    ungrounded exception and only when the schema declares that field boolean; the separate verifier must pass.
    """
    if not isinstance(records, list):
        return "records must be a non-empty list"
    if not records:
        return "records must contain at least 1 record"
    if len(records) > MAX_RECORDS:
        return f"records contain {len(records)} items, above the maximum of {MAX_RECORDS}"
    if schema is not None and not isinstance(schema, dict):
        return "records schema must be a dict"

    minimum = maximum = None
    required_fields: list[str] | None = None
    strict_fields = False
    if schema:
        minimum, maximum, why = _schema_bounds(schema)
        if why:
            return why
        required_fields, why = _schema_fields(schema)
        if why:
            return why
        strict_fields = bool(schema.get("strict_fields"))
    if minimum is not None and len(records) < minimum:
        return f"records contain {len(records)} items, fewer than schema min_items {minimum}"
    if maximum is not None and len(records) > maximum:
        return f"records contain {len(records)} items, more than schema max_items {maximum}"

    def folded_strings(values: Any) -> set[str]:
        if isinstance(values, str):
            values = (values,)
        if not isinstance(values, (list, tuple, set, frozenset)):
            return set()
        return {folded for value in values if isinstance(value, str) and (folded := fold_text(value))}

    final_url = str(page_url or "")
    evidence_pages = [{
        "url": final_url,
        "text": fold_text(page_text_folded),
        "title": fold_text(final_title_folded),
        "hrefs": normalize_hrefs(final_links, final_url or None),
        "attrs": folded_strings(attribute_values),
    }]
    if not page_snapshots_truncated and isinstance(page_snapshots, (list, tuple)):
        for snapshot in page_snapshots:
            if not isinstance(snapshot, dict) or snapshot.get("truncated"):
                continue
            snap_url = str(snapshot.get("url") or "")
            attrs = (snapshot.get("attributes") if snapshot.get("attributes") is not None else
                     snapshot.get("attrs", snapshot.get("attribute_values")))
            links = snapshot.get("links") if snapshot.get("links") is not None else snapshot.get("hrefs")
            evidence_pages.append({
                "url": snap_url,
                "text": fold_text(snapshot.get("text") or snapshot.get("page_text") or ""),
                "title": fold_text(snapshot.get("title") or ""),
                "hrefs": normalize_hrefs(links, snap_url or None),
                "attrs": folded_strings(attrs),
            })
    downloads = {fold_text(value) for value in (download_vals or set()) if fold_text(value)}
    quotes = {fold_text(value) for value in (evidence_quotes or set()) if fold_text(value)}
    field_types = schema_field_types(schema)

    first_keys: set[str] | None = None
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            return f"record {index} must be a dict of fields"
        if not record:
            return f"record {index} must contain at least 1 field"
        if len(record) > MAX_RECORD_FIELDS:
            return f"record {index} has {len(record)} fields, above the maximum of {MAX_RECORD_FIELDS}"
        for name in record:
            if not isinstance(name, str) or not name.strip():
                return f"record {index} has an empty or non-string field name"

        keys = set(record)
        if first_keys is None:
            first_keys = keys
        elif keys != first_keys:
            missing = sorted(first_keys - keys)
            extra = sorted(keys - first_keys)
            if missing:
                return f"record {index} field {missing[0]!r} is missing; record field names are inconsistent"
            return f"record {index} field {extra[0]!r} is unexpected; record field names are inconsistent"

        if required_fields:
            for name in required_fields:
                if name not in record:
                    return f"record {index} field {name!r} is required by the schema"
            if strict_fields:
                extra = sorted(keys - set(required_fields))
                if extra:
                    return f"record {index} field {extra[0]!r} is not allowed by strict_fields"

        non_empty = 0
        first_empty = None
        for name, value in record.items():
            declared_type = field_types.get(name)
            if isinstance(value, bool):
                if declared_type == "boolean":
                    non_empty += 1
                    continue
                return (f"record {index} field {name!r} must be a non-empty string or number, "
                        f"got {type(value).__name__}")
            if isinstance(value, str):
                text = value
            elif isinstance(value, (int, float)):
                text = str(value)
            else:
                return (f"record {index} field {name!r} must be a non-empty string or number, "
                        f"got {type(value).__name__}")
            if not text.strip():
                if text != "":
                    return f"record {index} field {name!r} is empty"
                if first_empty is None:
                    first_empty = name
                continue
            non_empty += 1
            folded = fold_text(text)
            parsed_number = _parse_numeric_value(text)
            if parsed_number is None and isinstance(value, (int, float)):
                try:
                    numeric = Decimal(str(value))
                    parsed_number = (numeric, "." in str(value)) if numeric.is_finite() else None
                except InvalidOperation:
                    parsed_number = None
            grounded = folded in downloads or folded in quotes
            for evidence in evidence_pages:
                if grounded:
                    break
                if parsed_number is not None:
                    text_hit = _numeric_in_text(parsed_number[0], evidence["text"])
                else:
                    text_hit = folded in evidence["text"]
                url_forms = _url_value_forms(folded, evidence["url"] or None)
                url_hit = bool(url_forms & evidence["hrefs"])
                grounded = text_hit or folded == evidence["title"] or folded in evidence["attrs"] or url_hit
            if not grounded:
                return f"record {index} field {name!r} value {text[:120]!r} is not grounded verbatim"
        if non_empty == 0:
            return f"record {index} field {first_empty!r} is empty"
    return None


def infer_output_type(output: Any) -> str:
    if isinstance(output, list):
        return "records"
    if isinstance(output, dict):
        return "dict"
    if isinstance(output, str):
        return "str"
    return "none"


def _merged_run_view(out: dict) -> dict:
    last = out.get("last_run")
    view = dict(last) if isinstance(last, dict) else {}
    view.update({k: v for k, v in out.items() if v is not None})
    return view


def _error_list(value: Any) -> list[str]:
    if value in (None, ""):
        return []
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value]
    return [str(value)]


def _merge_visited_urls(*values: Any, limit: int = 50) -> list[str]:
    merged: list[str] = []
    for value in values:
        if isinstance(value, str):
            items = (value,)
        elif isinstance(value, (list, tuple)):
            items = value
        else:
            continue
        for item in items:
            if isinstance(item, str) and item and item not in merged:
                if len(merged) >= limit:
                    return merged
                merged.append(item)
    return merged


MAX_REQUEST_EVIDENCE = 200
_MAX_REQUEST_EVIDENCE = MAX_REQUEST_EVIDENCE
REQUEST_AUDIT_TRUNCATED = ("request audit truncated: more requests or redirects than the evidence cap were "
                           "observed, so this step's network side effects are unverifiable")
_ATTEMPT_LIST_KEYS = ("attempts", "runs", "run_results", "tries")
_AGGREGATE_REQUEST_KEYS = ("requests_all", "all_requests", "request_log")


def _raw_request_parts(req: Any) -> tuple[str, str, bool] | None:
    method = url = None
    navigation = False
    if isinstance(req, (list, tuple)) and len(req) >= 2:
        method, url = req[0], req[1]
        navigation = bool(req[2]) if len(req) >= 3 else False
    elif isinstance(req, dict):
        method, url = req.get("method"), req.get("url")
        navigation = bool(req.get("navigation") or req.get("main_frame") or req.get("is_navigation") or req.get("nav"))
    if method is None or url is None:
        return None
    return str(method).upper(), str(url), navigation


def _normalised_requests(raw_log: Any) -> list[dict[str, str]]:
    if not isinstance(raw_log, (list, tuple)):
        return []
    out: list[dict[str, str]] = []
    for req in raw_log:
        parts = _raw_request_parts(req)
        if parts is None:
            continue
        method, url, _navigation = parts
        out.append({"method": method, "url": url})
    return out


def _attempt_outputs(out: dict) -> list[dict]:
    """Best-effort chronological run dictionaries carried by a solve output."""
    attempts: list[dict] = []
    seen: set[int] = set()
    for key in _ATTEMPT_LIST_KEYS:
        value = out.get(key)
        if not isinstance(value, (list, tuple)):
            continue
        for item in value:
            if isinstance(item, dict) and id(item) not in seen:
                seen.add(id(item))
                attempts.append(item)
    last_run = out.get("last_run")
    if isinstance(last_run, dict) and id(last_run) not in seen:
        seen.add(id(last_run))
        attempts.append(last_run)
    return attempts


def _append_log_without_copy_overlap(merged: list[dict[str, str]], entries: list[dict[str, str]]) -> None:
    # Some writers keep last_run as a copy of the final attempt.  Do not double-count that copy, while
    # preserving duplicates that occur inside one real request log.
    if entries and len(entries) <= len(merged) and merged[-len(entries):] == entries:
        return
    merged.extend(entries)


def _request_logs(out: dict) -> list[list]:
    for key in _AGGREGATE_REQUEST_KEYS:
        aggregate = out.get(key)
        if isinstance(aggregate, (list, tuple)) and aggregate:
            return [aggregate]
    logs = []
    seen_logs: set[int] = set()
    for attempt in _attempt_outputs(out):
        raw = attempt.get("requests")
        if isinstance(raw, (list, tuple)) and id(raw) not in seen_logs:
            seen_logs.add(id(raw))
            logs.append(raw)
    raw = out.get("requests")
    if isinstance(raw, (list, tuple)) and id(raw) not in seen_logs:
        logs.append(raw)
    return logs


def _request_evidence(out: dict, limit: int = _MAX_REQUEST_EVIDENCE) -> tuple[list[dict[str, str]], bool]:
    """Merged request evidence and whether it overflowed *limit* (overflow is never dropped silently)."""
    merged: list[dict[str, str]] = []
    for raw_log in _request_logs(out):
        entries = _normalised_requests(raw_log)
        if entries:
            _append_log_without_copy_overlap(merged, entries)
        if len(merged) > limit:
            return merged[:limit], True
    return merged, False


def _chain_urls(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value] if value else []
    if not isinstance(value, (list, tuple)):
        return []
    urls: list[str] = []
    for item in value:
        url = None
        if isinstance(item, str):
            url = item
        elif isinstance(item, dict):
            url = item.get("url") or item.get("to") or item.get("final_url")
        if isinstance(url, str) and url:
            urls.append(url)
    return urls


def _explicit_redirect_chains(out: dict) -> list[list[str]]:
    chains: list[list[str]] = []
    top_level = _chain_urls(out.get("redirect_chain"))
    if top_level:
        chains.append(top_level)
    for attempt in _attempt_outputs(out):
        chain = _chain_urls(attempt.get("redirect_chain"))
        if chain:
            chains.append(chain)
    return chains


def _redirect_chain_evidence(out: dict, limit: int = _MAX_REQUEST_EVIDENCE) -> tuple[list[str], bool]:
    merged: list[str] = []
    for chain in _explicit_redirect_chains(out):
        if chain and len(chain) <= len(merged) and merged[-len(chain):] == chain:
            continue
        merged.extend(chain)
    if not merged:
        # rt.py records each main-frame navigation request, including redirect hops that never become
        # separate visited page URLs.  Keep that navigation chain as safety evidence without adding it
        # to visited_urls (which remains page-navigation provenance).
        for raw_log in _request_logs(out):
            navigation_urls: list[str] = []
            for req in raw_log:
                parts = _raw_request_parts(req)
                if parts is not None and parts[2]:
                    navigation_urls.append(parts[1])
            if navigation_urls and len(navigation_urls) <= len(merged) and merged[-len(navigation_urls):] == navigation_urls:
                continue
            merged.extend(navigation_urls)
    return merged[:limit], len(merged) > limit


def receipt_from_solve(spec: StepSpec | dict, out: dict, site: str | None = None) -> ExecutionReceipt:
    """Map a solve_script result into the canonical, fail-closed execution receipt."""
    if not isinstance(out, dict):
        raise TypeError(f"solve output must be a dict, got {type(out).__name__}")
    step = StepSpec.from_task(spec)

    if out.get("blocked_policy"):
        status = "blocked_policy"
    elif out.get("external"):
        status = "external"
    elif out.get("needs_sign_in"):
        status = "needs_sign_in"
    elif out.get("verified") and out.get("ok_run"):
        status = "ok"
    elif out.get("shots") or out.get("errors"):
        status = "abstained"
    else:
        status = "failed"

    output = out.get("answer") if status == "ok" else None
    view = _merged_run_view(out)
    evidence = {}
    for key in ("downloads", "evidence", "computation", "final_inputs"):
        if view.get(key):
            evidence[key] = view[key]
    last_run = out.get("last_run") if isinstance(out.get("last_run"), dict) else {}
    existing_evidence = view.get("evidence") if isinstance(view.get("evidence"), dict) else {}
    visited_urls = _merge_visited_urls(existing_evidence.get("visited_urls"), last_run.get("visited_urls"),
                                       out.get("visited_urls"))
    if visited_urls:
        evidence["visited_urls"] = visited_urls
    requests, requests_overflow = _request_evidence(out)
    if requests:
        evidence["requests"] = requests
    redirect_chain, redirects_overflow = _redirect_chain_evidence(out)
    if redirect_chain:
        evidence["redirect_chain"] = redirect_chain
    errors = _error_list(out.get("errors"))
    if requests_overflow or redirects_overflow or out.get("requests_truncated") or last_run.get("requests_truncated"):
        # Fail closed: downstream safety must treat an incomplete request audit as unverifiable, not as clean.
        evidence["requests_truncated"] = True
        errors.append(REQUEST_AUDIT_TRUNCATED)
    timing = out.get("timing_s")
    external = out.get("external")

    return ExecutionReceipt(
        task_id=step.id,
        site=site or step.site or "",
        task_kind=step.task_kind,
        effect_class=step.effect_class,
        status=status,
        verified=bool(out.get("verified")),
        output=output,
        output_type=infer_output_type(output),
        final_url=view.get("final_url"),
        final_title=view.get("final_title"),
        final_text=(str(view["final_text"])[:20000] if isinstance(view.get("final_text"), str) else None),
        final_template=view.get("final_template") or view.get("shape_template"),
        mapped=bool((out.get("automap") or {}).get("mapped") or out.get("mapped")),
        session_id=view.get("session_id") or step.session_id,
        session_alive=bool(view.get("session_alive")),
        side_effects=observed_side_effects(view),
        script_actions=definite_script_actions(view),
        script_opaque_calls=opaque_script_calls(view),
        evidence=evidence,
        reuse_tier=out.get("reuse") or out.get("reuse_tier"),
        llm_calls=float(out.get("llm_calls") or 0.0),
        usd=float(out.get("usd") or 0.0),
        latency_s=float(out.get("latency_s") or 0.0),
        timing_s=dict(timing) if isinstance(timing, dict) else {},
        errors=errors,
        external=external if isinstance(external, str) else None,
    )
