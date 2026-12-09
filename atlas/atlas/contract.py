"""Typed step contracts, execution receipts, and deterministic leaf-run policy checks."""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import asdict, dataclass, field, fields as dataclass_fields
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import unquote, urldefrag, urljoin, urlsplit, urlunsplit

SCHEMA_VERSION = 1
TASK_KINDS = ("extract_value", "extract_records", "navigate", "mutate")
EFFECT_CLASSES = ("read_only", "session_write", "external_commit")
RECEIPT_STATUSES = ("ok", "failed", "abstained", "blocked_policy", "external", "needs_sign_in")
MAX_RECORDS = 5000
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


def forced_params_from(task: Any) -> dict | None:
    """Best-effort forced call-action slot values carried by a spec or legacy task dict.

    The compass initially passed these values out-of-band while StepSpec had no field for them.  Read the
    canonical field first, then tolerate a dynamic ``params``/``metadata`` carrier used by that bridge.  A
    ``params`` carrier is itself the slot-value dict; ``metadata`` must name ``forced_params`` explicitly.
    """
    if isinstance(task, dict):
        direct = task.get("forced_params")
        params = task.get("params")
        metadata = task.get("metadata")
    else:
        direct = getattr(task, "forced_params", None)
        params = getattr(task, "params", None)
        metadata = getattr(task, "metadata", None)
    if isinstance(direct, dict):
        return dict(direct)
    if isinstance(params, dict):
        nested = params.get("forced_params")
        if isinstance(nested, dict):
            return dict(nested)
        if params and all(isinstance(k, str) for k in params):
            return dict(params)
    if isinstance(metadata, dict) and isinstance(metadata.get("forced_params"), dict):
        return dict(metadata["forced_params"])
    return None


def max_external_operations_from(task: Any) -> int | None:
    """Leaf-side irreversible-operation allowance carried as contract metadata.

    The engine initially duck-types ``spec.max_external_operations``; some adapters instead carry
    ``params["__max_external_operations"]``. Either spelling must survive the legacy task-dict bridge.
    """
    if isinstance(task, dict):
        direct = task.get("max_external_operations")
        params = task.get("params")
    else:
        direct = getattr(task, "max_external_operations", None)
        params = getattr(task, "params", None)
    value = direct
    if value is None and isinstance(params, dict):
        value = params.get("__max_external_operations")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise TypeError("max_external_operations must be a non-negative integer or None")
    return value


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
    forced_params: dict | None = None
    max_external_operations: int | None = None
    allowed_hosts: tuple[str, ...] | list[str] | str | None = None
    operator_allowed_hosts: tuple[str, ...] | list[str] | str | None = None
    original_goal: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.task, str):
            raise TypeError("task must be a string")
        self.task_kind = normalize_task_kind(self.task_kind)
        self.effect_class = normalize_effect_class(self.effect_class, self.task_kind)
        if self.output_schema is not None and not isinstance(self.output_schema, dict):
            raise TypeError("output_schema must be a dict or None")
        if self.postcondition is not None and not isinstance(self.postcondition, dict):
            raise TypeError("postcondition must be a dict or None")
        if self.forced_params is not None and not isinstance(self.forced_params, dict):
            raise TypeError("forced_params must be a dict or None")
        self.max_external_operations = max_external_operations_from(self)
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
            forced_params=forced_params_from(task),
            max_external_operations=max_external_operations_from(task),
            allowed_hosts=task.get("allowed_hosts"),
            operator_allowed_hosts=task.get("operator_allowed_hosts"),
            original_goal=task.get("original_goal"),
        )

    def to_task_dict(self) -> dict:
        """Legacy solver-shaped task dict with the contract keys explicit."""
        out = {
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
        forced = forced_params_from(self)
        if forced is not None:
            out["forced_params"] = forced
        max_ops = max_external_operations_from(self)
        if max_ops is not None:
            out["max_external_operations"] = max_ops
        if self.allowed_hosts is not None:
            out["allowed_hosts"] = self.allowed_hosts
        if self.operator_allowed_hosts is not None:
            out["operator_allowed_hosts"] = self.operator_allowed_hosts
        if self.original_goal is not None:
            out["original_goal"] = self.original_goal
        return out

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
    record_identity: dict[str, Any] | None = None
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
        """Public serialized receipt form; internal untruncated captures are deliberately excluded."""
        data = asdict(self)
        if data.get("record_identity") is None:
            data.pop("record_identity", None)
        data.pop("_raw_final_text", None)
        return data

    def to_public_dict(self) -> dict:
        """Explicit public-export spelling used by callers that serialize or write JSONL."""
        return self.to_dict()

    def to_internal_dict(self) -> dict:
        """In-memory receipt shape, including the untruncated capture needed by engine provenance."""
        data = self.to_dict()
        raw = getattr(self, "_raw_final_text", None)
        if isinstance(raw, str):
            data["_raw_final_text"] = raw
        return data

    def __getitem__(self, key: str) -> Any:
        if key == "_raw_final_text":
            return getattr(self, key, None)
        if any(f.name == key for f in dataclass_fields(self)):
            return getattr(self, key)
        raise KeyError(key)

    def get(self, key: str, default: Any = None) -> Any:
        try:
            return self[key]
        except KeyError:
            return default

    @classmethod
    def from_dict(cls, data: dict) -> "ExecutionReceipt":
        if not isinstance(data, dict):
            raise TypeError(f"receipt data must be a dict, got {type(data).__name__}")
        names = {f.name for f in dataclass_fields(cls)}
        receipt = cls(**{k: v for k, v in data.items() if k in names})
        raw = data.get("_raw_final_text")
        if isinstance(raw, str):
            receipt._raw_final_text = raw
        return receipt

    @property
    def ok(self) -> bool:
        return self.status == "ok" and self.verified

    @property
    def page_excerpt(self) -> str | None:
        """Bounded page-text provenance export, including matched answer windows when truncation required them."""
        if isinstance(self.evidence, dict) and isinstance(self.evidence.get("page_excerpt"), str):
            return self.evidence["page_excerpt"]
        if isinstance(self.final_text, str):
            return self.final_text[:FINAL_TEXT_EXPORT_CHARS]
        return None


def check_policy(spec: StepSpec) -> str | None:
    """Fail-closed commit policy; None means the step may execute."""
    if spec.effect_class == "external_commit" and not spec.approved_commit:
        return POLICY_REFUSAL
    return None


_PASSIVE_INFRA_COOKIE_NAMES = frozenset({
    "__cf_bm", "cf_clearance", "_cfuvid", "_abck", "bm_sz", "ak_bmsc", "aws-waf-token",
})


def _mutation_without_passive_infra_cookies(mutation: dict, *, read_only: bool = True) -> dict | None:
    """Drop passive CDN/WAF bot-manager cookie noise on read-only steps while preserving write-step
    and slot-bearing cookie audits."""
    if not read_only or str(mutation.get("kind") or "") != "cookie_change":
        return mutation
    if mutation.get("carries_slot"):
        return mutation  # a cookie mutation carrying a task slot value is never passive noise
    names = mutation.get("names")
    if not isinstance(names, (list, tuple)):
        return mutation  # malformed audit rows fail closed and remain visible
    raw_slot_names = mutation.get("slot_names")
    if raw_slot_names is not None and not isinstance(raw_slot_names, (list, tuple)):
        return mutation
    protected = {str(n) for n in (raw_slot_names or ())}
    kept = [name for name in names if str(name) not in _PASSIVE_INFRA_COOKIE_NAMES or str(name) in protected]
    if len(kept) == len(names):
        return mutation
    if not kept:
        return None
    out = dict(mutation)
    out["names"] = kept
    return out


def observed_side_effects(res: dict | None, *, read_only: bool = True) -> list[dict]:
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
        if method_text not in _READ_METHODS and request_is_write_for_read_only(req, res.get("final_url")):
            effect = {"kind": "http_write", "method": method_text, "url": str(url)}
            if isinstance(req, dict):
                for flag in ("sends_slot", "slot", "carries_slot"):
                    if req.get(flag) is not None:
                        effect[flag] = req.get(flag)
            elif isinstance(req, (list, tuple)) and len(req) >= 4 and bool(req[3]):
                effect["sends_slot"] = True
            out.append(effect)
    for mutation in res.get("mutations") or []:
        if isinstance(mutation, dict):
            clean = _mutation_without_passive_infra_cookies(mutation, read_only=read_only)
            if clean is not None:
                out.append(dict(clean))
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

    if post.get("require_side_effect") and not observed_side_effects(res, read_only=(spec.effect_class == "read_only")):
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


_SCHEMA_TYPE_ALIASES = {"int": "integer", "float": "number", "double": "number", "decimal": "number",
                       "bool": "boolean", "str": "string"}
_SCHEMA_SCALAR_TYPES = {"string", "number", "integer", "boolean", "null"}


def _canonical_schema_scalar_type(value: Any) -> str | None:
    """Canonical scalar type name for a schema type declaration or property spec."""
    if isinstance(value, dict):
        value = value.get("type")
    if not isinstance(value, str):
        return None
    kind = _SCHEMA_TYPE_ALIASES.get(value.strip().casefold(), value.strip().casefold())
    return kind if kind in _SCHEMA_SCALAR_TYPES else None


def _schema_scalar_type_list(value: Any) -> tuple[tuple[str, ...] | None, str | None]:
    """Canonical scalar types in one JSON-schema ``type`` declaration, or a malformed-schema error."""
    if isinstance(value, dict):
        value = value.get("type")
    if value is None:
        return None, None
    if isinstance(value, str):
        kind = _canonical_schema_scalar_type(value)
        return ((kind,) if kind else None), None
    if isinstance(value, (list, tuple)):
        if not value:
            return None, "schema type list must be non-empty"
        kinds: list[str] = []
        for item in value:
            if not isinstance(item, str):
                return None, "schema type list entries must be strings"
            kind = _canonical_schema_scalar_type(item)
            if not kind:
                return None, f"unsupported schema type {item!r} in type list"
            if kind not in kinds:
                kinds.append(kind)
        return tuple(kinds), None
    return None, "schema type must be a string or list of strings"


def _collect_schema_scalar_type_names(schema: Any) -> list[str]:
    """Canonical scalar type names declared by a top-level scalar schema or scalar union."""
    out: list[str] = []

    def note(kind: str | None) -> None:
        if kind and kind not in out:
            out.append(kind)

    def walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        raw_type = node.get("type")
        if isinstance(raw_type, str):
            note(_canonical_schema_scalar_type(raw_type))
        elif isinstance(raw_type, (list, tuple)):
            for item in raw_type:
                if isinstance(item, str):
                    note(_canonical_schema_scalar_type(item))
        for keyword in ("anyOf", "oneOf"):
            branches = node.get(keyword)
            if isinstance(branches, (list, tuple)):
                for branch in branches:
                    walk(branch)

    walk(schema)
    return out


def _output_schema_scalar_types(schema: dict | None) -> tuple[str, ...]:
    """Canonical sorted top-level scalar types, including nullable and union scalar forms."""
    return tuple(sorted(_collect_schema_scalar_type_names(schema))) if isinstance(schema, dict) else ()


def _output_schema_scalar_type(schema: dict | None) -> str | None:
    """The schema's single canonical top-level scalar type, if it declares exactly one."""
    types = _output_schema_scalar_types(schema)
    return types[0] if len(types) == 1 else None


def _schema_scalar_value_matches(value: Any, kind: str) -> bool:
    """JSON scalar type check shared by top-level answers and object/record fields."""
    return ((kind == "null" and value is None)
            or (kind == "string" and isinstance(value, str))
            or (kind == "boolean" and isinstance(value, bool))
            or (kind == "integer" and isinstance(value, int) and not isinstance(value, bool))
            or (kind == "number" and ((isinstance(value, int) and not isinstance(value, bool))
                                      or (isinstance(value, float) and math.isfinite(value)))))


def _scalar_schema_union_match(value: Any, schema: dict, keyword: str) -> tuple[bool | None, str | None]:
    """Whether an anyOf/oneOf scalar union matches, with malformed or opaque branches failing closed."""
    raw = schema.get(keyword)
    if not isinstance(raw, (list, tuple)) or not raw:
        return None, f"schema {keyword} must be a non-empty list of schemas"
    matches = 0
    for index, branch in enumerate(raw):
        if not isinstance(branch, dict):
            return None, f"schema {keyword} branch {index} must be an object"
        matched, applies, why = _scalar_schema_constraint_match(value, branch)
        if why:
            return None, why
        if not applies:
            return None, f"schema {keyword} branch {index} must declare a scalar type"
        matches += int(matched)
    return (matches > 0 if keyword == "anyOf" else matches == 1), None


def _scalar_schema_constraint_match(value: Any, schema: dict | None) -> tuple[bool, bool, str | None]:
    """(matches, applies, schema error) for top-level scalar type/anyOf/oneOf constraints."""
    if not isinstance(schema, dict):
        return False, False, None
    checks: list[bool] = []
    if "type" in schema:
        kinds, why = _schema_scalar_type_list(schema.get("type"))
        if why:
            return False, True, why
        if kinds:
            checks.append(any(_schema_scalar_value_matches(value, kind) for kind in kinds))
    for keyword in ("anyOf", "oneOf"):
        if keyword in schema:
            matched, why = _scalar_schema_union_match(value, schema, keyword)
            if why:
                return False, True, why
            checks.append(bool(matched))
    if not checks:
        return False, False, None
    return all(checks), True, None


def _scalar_schema_type_error(value: Any, kind: str) -> str:
    return f"output contract mismatch: answer is {type(value).__name__}, not schema type {kind}"


def _scalar_schema_expected_error(value: Any, schema: dict | None) -> str:
    kinds = _output_schema_scalar_types(schema)
    if len(kinds) == 1:
        return _scalar_schema_type_error(value, kinds[0])
    expected = "one of " + ", ".join(kinds) if kinds else "the declared scalar type"
    return f"output contract mismatch: answer is {type(value).__name__}, not schema type {expected}"


def schema_field_types(schema: dict | None) -> dict[str, str]:
    """Declared scalar types per record field.

    The compass's compact schema may be ``{"stock_count": "int"}`` directly, or use ``field_types``/``types``;
    JSON-schema-shaped callers may use ``properties`` either at the top level or under ``items``. Unknown or
    malformed entries simply grant no type-based grounding exception.
    """
    if not isinstance(schema, dict):
        return {}
    out: dict[str, str] = {}

    def note(name: Any, value: Any, replace: bool = False) -> None:
        kind = _canonical_schema_scalar_type(value)
        if isinstance(name, str) and name.strip() and kind and (replace or name.strip() not in out):
            out[name.strip()] = kind

    for key in ("field_types", "types"):
        raw = schema.get(key)
        if isinstance(raw, dict):
            for name, value in raw.items():
                note(name, value, replace=True)
    known = {"field_types", "types", "properties", "items", "fields", "strict_fields", "min_items", "max_items",
             "required", "additionalProperties", "type"}
    if schema and not (set(schema) & known):
        compact = {name.strip(): kind for name, value in schema.items()
                   if isinstance(name, str) and name.strip() and (kind := _canonical_schema_scalar_type(value))}
        if len(compact) == len(schema):
            out.update(compact)
    containers = [schema]
    if isinstance(schema.get("items"), dict):
        containers.append(schema["items"])
    for container in containers:
        properties = container.get("properties")
        if isinstance(properties, dict):
            for name, value in properties.items():
                note(name, value)
    return out


def _schema_array_type(value: Any) -> bool:
    """Whether one field type declaration means a JSON array/list."""
    if isinstance(value, dict):
        value = value.get("type")
    return isinstance(value, str) and value.strip().casefold() in {"array", "list"}


def schema_field_array_types(schema: dict | None) -> set[str]:
    """Field names declared as arrays by compact ``field_types`` or JSON Schema ``properties``."""
    if not isinstance(schema, dict):
        return set()
    out: set[str] = set()

    def note(name: Any, value: Any) -> None:
        if isinstance(name, str) and name.strip() and _schema_array_type(value):
            out.add(name.strip())

    for key in ("field_types", "types"):
        raw = schema.get(key)
        if isinstance(raw, dict):
            for name, value in raw.items():
                note(name, value)
    known = {"field_types", "types", "properties", "items", "fields", "strict_fields", "min_items", "max_items",
             "required", "additionalProperties", "type"}
    if schema and not (set(schema) & known):
        compact = {name: value for name, value in schema.items() if isinstance(name, str)}
        if len(compact) == len(schema):
            for name, value in compact.items():
                note(name, value)
    containers = [schema]
    if isinstance(schema.get("items"), dict):
        containers.append(schema["items"])
    for container in containers:
        properties = container.get("properties")
        if isinstance(properties, dict):
            for name, value in properties.items():
                note(name, value)
    return out


def schema_array_item_schema(schema: dict | None, field: str) -> dict | None:
    """The JSON-schema ``items`` object for one array-typed object field, when declared."""
    if not isinstance(schema, dict) or not isinstance(field, str) or not field.strip():
        return None
    field = field.strip()
    containers = [schema]
    if isinstance(schema.get("items"), dict):
        containers.append(schema["items"])
    for container in containers:
        properties = container.get("properties")
        if not isinstance(properties, dict):
            continue
        prop = properties.get(field)
        if not _schema_array_type(prop) or not isinstance(prop, dict):
            continue
        items = prop.get("items")
        if isinstance(items, dict):
            return items
    return None


def schema_array_records_schema(schema: dict | None, field: str) -> dict | None:
    """Array wrapper around a declared object-item schema, suitable for record-list validation."""
    if not isinstance(schema, dict) or not isinstance(field, str) or not field.strip():
        return None
    field = field.strip()
    compact = schema.get(field)
    if isinstance(compact, dict) and any(key in compact for key in ("fields", "field_types", "types", "properties", "items")):
        out = dict(compact)
        out["type"] = "array"
        return out
    item = schema_array_item_schema(schema, field)
    if item is None:
        return None
    out = {"type": "array", "items": item}
    prop = None
    properties = schema.get("properties")
    if isinstance(properties, dict):
        prop = properties.get(field)
    if isinstance(prop, dict):
        if isinstance(prop.get("minItems"), int) and not isinstance(prop.get("minItems"), bool):
            out["min_items"] = prop["minItems"]
        if isinstance(prop.get("maxItems"), int) and not isinstance(prop.get("maxItems"), bool):
            out["max_items"] = prop["maxItems"]
    return out


def normalized_output_schema(schema: dict | None) -> dict:
    """Canonical key/type view of the compact and JSON-schema output-schema shapes.

    Compact ``fields`` and JSON-schema ``required`` are required keys. ``strict_fields`` or
    ``additionalProperties: false`` rejects keys outside the declared ``fields``/``properties`` set. A
    whole-schema compact type map (``{"stock": "boolean"}``) is the shorthand for required fields of those
    types; ``field_types`` inside a larger schema only supplies types unless the keys are declared separately.
    """
    scalar_types = _output_schema_scalar_types(schema)
    shape = {"required": [], "allowed": [], "strict": False, "field_types": schema_field_types(schema),
             "scalar_type": scalar_types[0] if len(scalar_types) == 1 else None,
             "scalar_types": list(scalar_types), "error": None}
    if not isinstance(schema, dict) or not schema:
        return shape
    required: list[str] = []
    allowed: list[str] = []
    error = None

    def note_allowed(value: Any) -> None:
        if isinstance(value, str) and value.strip() and value.strip() not in allowed:
            allowed.append(value.strip())

    def note_required(value: Any) -> None:
        if isinstance(value, str) and value.strip():
            name = value.strip()
            if name not in required:
                required.append(name)
            note_allowed(name)

    def add_required(raw: Any, source: str) -> None:
        nonlocal error
        if raw is None:
            return
        if not isinstance(raw, (list, tuple)) or any(not isinstance(v, str) or not v.strip() for v in raw):
            error = error or f"schema {source} must be a list of field names"
            return
        for value in raw:
            note_required(value)

    fields, fields_why = _schema_fields(schema)
    if fields_why:
        error = fields_why
    for name in fields or []:
        note_required(name)

    containers = [("schema", schema)]
    if isinstance(schema.get("items"), dict):
        containers.append(("schema items", schema["items"]))
    strict = bool(schema.get("strict_fields"))
    for label, container in containers:
        add_required(container.get("required"), f"{label} required")
        properties = container.get("properties")
        if isinstance(properties, dict):
            for name in properties:
                note_allowed(name)
        if container.get("additionalProperties") is False or container.get("strict_fields") is True:
            strict = True

    for name in shape["field_types"]:
        note_allowed(name)

    known = {"field_types", "types", "properties", "items", "fields", "strict_fields", "min_items", "max_items",
             "required", "additionalProperties", "type"}
    if schema and not (set(schema) & known):
        compact = shape["field_types"]
        if len(compact) == len(schema):
            for name in compact:
                note_required(name)

    shape.update(required=required, allowed=allowed, strict=strict, error=error)
    return shape


def validate_output_keys(answer: Any, schema: dict | None) -> str | None:
    """First top-level-type/required/extra-key output-contract mismatch, or None."""
    if not schema or not isinstance(schema, dict):
        return None
    declared = str(schema.get("type") or "").strip().casefold()
    # Normalize before the scalar early return: compact object schemas are object contracts even when
    # they omit the JSON-schema ``type: object`` key.
    shape = normalized_output_schema(schema)
    if shape["error"]:
        return shape["error"]
    array_schema = declared == "array" or (not declared and any(k in schema for k in ("items", "min_items", "max_items")))
    compact_object = (not array_schema) and bool(shape["required"] or (shape["strict"] and shape["allowed"]))
    scalar_matches, scalar_schema, scalar_schema_error = _scalar_schema_constraint_match(answer, schema)
    if scalar_schema_error:
        return scalar_schema_error
    explicit_object = declared == "object" or (not declared and ("required" in schema or "properties" in schema))
    if explicit_object and not isinstance(answer, dict):
        return f"output contract mismatch: answer must be an object, got {type(answer).__name__}"
    if compact_object and not isinstance(answer, (dict, list)):
        return f"output contract mismatch: answer must be an object, got {type(answer).__name__}"
    if array_schema and not isinstance(answer, list):
        return f"output contract mismatch: answer must be an array, got {type(answer).__name__}"
    if scalar_schema:
        if isinstance(answer, (dict, list)):
            return f"output contract mismatch: answer must be a scalar, got {type(answer).__name__}"
        if not scalar_matches:
            return _scalar_schema_expected_error(answer, schema)
        return None
    if not isinstance(answer, (dict, list)):
        return None
    required = shape["required"]
    if not required and not shape["strict"]:
        return None
    rows = [answer] if isinstance(answer, dict) else answer
    allowed = set(shape["allowed"])
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        where = "answer" if isinstance(answer, dict) else f"record {index}"
        missing = [name for name in required if name not in row]
        extra = sorted(str(key) for key in row if key not in allowed) if shape["strict"] else []
        if not missing and not extra:
            continue
        parts = []
        if missing:
            parts.append(f"missing required key(s) {missing}")
        if extra:
            parts.append(f"unexpected key(s) {extra}")
        return "output contract mismatch: " + where + " " + "; ".join(parts)
    return None


def validate_output_contract(answer: Any, schema: dict | None) -> str | None:
    """Required/extra keys and declared scalar types for a scalar, dict or records answer, or None."""
    return validate_output_keys(answer, schema) or validate_schema_types(answer, schema)


def _contract_json_value(value: Any) -> Any:
    """Deterministic JSON-shaped form of a contract value; unknown objects become type-tagged reprs."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else {"type": "float", "repr": repr(value)}
    if isinstance(value, dict):
        return {str(k): _contract_json_value(value[k]) for k in sorted(value, key=lambda x: str(x))}
    if isinstance(value, (list, tuple)):
        return [_contract_json_value(item) for item in value]
    return {"type": type(value).__name__, "repr": repr(value)}


def output_contract_key(spec: StepSpec | dict) -> str:
    """Stable fingerprint of the output contract portion of an exact persistent-reuse request.

    The all-default contract is the empty key for compatibility with rows written by current callers.  Any
    answer_format, output_schema, postcondition or non-default task_kind makes a distinct fingerprint.
    """
    step = StepSpec.from_task(spec)
    answer_format = step.answer_format
    if isinstance(answer_format, str) and not answer_format.strip():
        answer_format = None
    output_schema = step.output_schema or None
    postcondition = step.postcondition or None
    parts = {"task_kind": step.task_kind, "answer_format": answer_format,
             "output_schema": output_schema, "postcondition": postcondition}
    if parts == {"task_kind": "extract_value", "answer_format": None, "output_schema": None, "postcondition": None}:
        return ""
    canonical = json.dumps(_contract_json_value(parts), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def validate_schema_types(answer: Any, schema: dict | None) -> str | None:
    """First declared scalar-type mismatch in a final scalar, dict or records answer, or None."""
    scalar_matches, scalar_schema, scalar_schema_error = _scalar_schema_constraint_match(answer, schema)
    if scalar_schema_error:
        return scalar_schema_error
    if scalar_schema:
        if scalar_matches:
            return None
        return _scalar_schema_expected_error(answer, schema)
    types = schema_field_types(schema)
    array_fields = schema_field_array_types(schema)
    if (not types and not array_fields) or not isinstance(answer, (dict, list)):
        return None
    rows = [answer] if isinstance(answer, dict) else answer
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        where = "answer" if isinstance(answer, dict) else f"record {index}"
        for name in sorted(array_fields):
            if name not in row:
                continue
            value = row[name]
            if not isinstance(value, list):
                message = f"field {name!r} must be a list/array, got {type(value).__name__}"
                return message if isinstance(answer, dict) else f"{where} {message}"
        for name, kind in types.items():
            if name not in row:
                continue
            value = row[name]
            if not _schema_scalar_value_matches(value, kind):
                return f"{where} field {name!r} is {type(value).__name__}, not schema type {kind}"
    return None


_CURRENCY_ISO = frozenset(
    "AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BRL BSD BTN BWP BYN BZD "
    "CAD CDF CHE CHF CHW CLP CNY COP COU CRC CUC CUP CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP "
    "GEL GHS GIP GMD GNF GTQ GYD HKD HNL HTG HUF IDR ILS INR IQD IRR ISK JMD JPY KES KGS KHR KMF KPW KRW "
    "KWD KYD KZT LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MXV MYR MZN NAD "
    "NGN NIO NOK NPR NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP "
    "SLE SLL SOS SRD SSP STN SVC SYP SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH UGX USD USN UYI UYU UYW "
    "UZS VED VES VND VUV WST XAF XAG XAU XBA XBB XBC XBD XCD XDR XOF XPD XPF XPT XSU XTS XUA XXX YER ZAR "
    "ZMW ZWL".split()
)
_CURRENCY_SYMBOLS = frozenset("$£€¥₹₽₩₪₺฿₫₦₴")
_CURRENCY_SYMBOL_PATTERN = "(?:" + "|".join(sorted((re.escape(c) for c in _CURRENCY_SYMBOLS), key=len, reverse=True)) + ")"
_CURRENCY_ISO_PATTERN = "(?:(?<![A-Za-z0-9_])(?:" + "|".join(sorted(_CURRENCY_ISO, reverse=True)) + "))"
_CURRENCY_PATTERN = f"(?:{_CURRENCY_SYMBOL_PATTERN}|{_CURRENCY_ISO_PATTERN})"
_NUMERIC_CORE = r"(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?"
# A complete currency-aware numeric scalar. The numeric part includes sign context, exponents and leading
# decimal points; a following letter always makes the whole thing one malformed token rather than a shorter number.
_NUMBER_TOKEN_RE = re.compile(rf"""
(?<![A-Za-z0-9_+.,-])
(?:(?:(?P<sign_before_currency>[+-])\s*)?(?P<prefix_currency>{_CURRENCY_PATTERN})(?:\s*(?P<sign_after_currency>[+-]))?\s*
 |(?P<sign_only>[+-])\s*)?
(?P<number>{_NUMERIC_CORE})
(?:\s*(?P<suffix_currency>{_CURRENCY_PATTERN}))?
(?![A-Za-z0-9_+-])(?![.,]\d)
""", re.IGNORECASE | re.VERBOSE)

# Scan form without a leading lookbehind: the left boundary is checked in `_iter_numeric_tokens` so a
# symbol-led amount still counts when the DOM concatenates adjacent element text ("Alpha$8").
_NUMBER_TOKEN_SCAN_RE = re.compile(rf"""
(?:(?:(?P<sign_before_currency>[+-])\s*)?(?P<prefix_currency>{_CURRENCY_PATTERN})(?:\s*(?P<sign_after_currency>[+-]))?\s*
 |(?P<sign_only>[+-])\s*)?
(?P<number>{_NUMERIC_CORE})
(?:\s*(?P<suffix_currency>{_CURRENCY_PATTERN}))?
(?![A-Za-z0-9_+-])(?![.,]\d)
""", re.IGNORECASE | re.VERBOSE)


@dataclass(frozen=True)
class _NumericValue:
    value: Decimal
    has_decimal_point: bool
    currency: str | None = None


_DOLLAR_UNSPECIFIED = "<dollar>"
# ISO codes whose unit is a dollar. A bare "$" means only "some dollar currency": it is not evidence for USD in
# particular, but it is compatible with an explicit dollar code nearby.
_DOLLAR_ISO = frozenset(
    "AUD BBD BMD BND BSD BZD CAD FJD GYD HKD JMD KYD LRD NAD NZD SBD SGD TTD TWD USD XCD ZWL".split()
)


def _canonical_currency(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    upper = text.upper()
    if text == "$":
        return _DOLLAR_UNSPECIFIED
    aliases = {"£": "GBP", "€": "EUR", "¥": "JPY"}
    if text in aliases:
        return aliases[text]
    return upper if upper in _CURRENCY_ISO else text


def _currency_compatible(required: str | None, found: str | None) -> bool:
    """Whether page evidence ``found`` may support the answer's currency ``required``.

    Compatibility is directional: explicit dollar-code evidence may support a bare "$" answer, but a bare "$"
    on the page never proves one particular dollar code (USD, CAD, ...) in the answer.
    """
    if required is None:
        return True
    if found is None:
        return False
    if required == found:
        return True
    return required == _DOLLAR_UNSPECIFIED and found in _DOLLAR_ISO


def _leading_iso_before(match) -> str | None:
    """An ISO code immediately beside a symbol-led numeric token (``CAD $12``)."""
    start = match.start()
    before = match.string[max(0, start - 16):start]
    lead = re.search(r"(?<![A-Za-z0-9_])([A-Za-z]{3})\s+$", before)
    if lead and lead.group(1).upper() in _CURRENCY_ISO:
        return lead.group(1)
    return None


def _numeric_from_match(match, leading_iso: str | None = None) -> _NumericValue | None:
    prefix = match.group("prefix_currency")
    suffix = match.group("suffix_currency")
    lead = leading_iso or _leading_iso_before(match)
    markers = [x for x in (lead, prefix, suffix) if x]
    iso_markers = [x for x in markers if x.upper() in _CURRENCY_ISO]
    symbol_markers = [x for x in markers if x.upper() not in _CURRENCY_ISO]
    if len(iso_markers) > 1 or len(symbol_markers) > 1 or len(markers) > 2:
        return None  # one scalar carries at most one ISO code and one symbol
    if iso_markers:
        currency = iso_markers[0].upper()  # an explicit ISO code beside the number takes precedence
    elif symbol_markers:
        currency = _canonical_currency(symbol_markers[0])
    else:
        currency = None
    signs = [x for x in (match.group("sign_before_currency"), match.group("sign_after_currency"),
                         match.group("sign_only")) if x]
    if len(signs) > 1:
        return None
    digits = match.group("number").replace(",", "")
    negative = signs and signs[0] == "-"
    try:
        value = Decimal(("-" if negative else "") + digits)
    except InvalidOperation:
        return None
    if not value.is_finite():
        return None
    mantissa = re.split(r"[eE]", digits, maxsplit=1)[0]
    return _NumericValue(value, "." in mantissa, currency)


def _parse_numeric_value(text: Any) -> _NumericValue | None:
    """The complete numeric scalar in `text`, including sign, exponent/leading point and any currency."""
    if isinstance(text, bool) or not isinstance(text, (str, int, float)):
        return None
    scalar = str(text).strip()
    match = _NUMBER_TOKEN_RE.fullmatch(scalar)
    if match:
        return _numeric_from_match(match)
    lead = re.fullmatch(r"([A-Za-z]{3})\s+(.+)", scalar, re.S)
    if lead and lead.group(1).upper() in _CURRENCY_ISO:
        nested = _NUMBER_TOKEN_RE.fullmatch(lead.group(2).strip())
        if nested:
            return _numeric_from_match(nested, leading_iso=lead.group(1))
    return None


def _numeric_left_boundary_ok(match) -> bool:
    """Complete-token left boundary; a currency symbol is itself a boundary after element-concatenated text."""
    start = match.start()
    if start == 0:
        return True
    previous = match.string[start - 1]
    if not re.match(r"[A-Za-z0-9_+.,-]", previous):
        return True
    prefix = match.group("prefix_currency")
    return bool(prefix in _CURRENCY_SYMBOLS and previous.isalpha())


def _iter_numeric_tokens(text: Any):
    for match in _NUMBER_TOKEN_SCAN_RE.finditer(str(text or "")):
        if not _numeric_left_boundary_ok(match):
            continue
        parsed = _numeric_from_match(match)
        if parsed is not None:
            yield parsed, match.start(), match.end()


_MONTH_WORD = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
               r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
# Compound date tokens whose hyphen/slash/dot separators hide a complete 4-digit year from the plain numeric scan
# ("05-Jul-2001" scans as the negative number -2001; "2001-07-05" has no complete token at all).
_DATE_YEAR_RES = (
    re.compile(rf"(?<![A-Za-z0-9])\d{{1,2}}([-/. ]){_MONTH_WORD}\1(?P<year>\d{{4}})(?![A-Za-z0-9]|[.,]\d)", re.I),
    re.compile(rf"(?<![A-Za-z0-9]){_MONTH_WORD}-(?P<year>\d{{4}})(?![A-Za-z0-9]|[.,]\d)", re.I),
    re.compile(r"(?<![\w.,+-])(?P<year>\d{4})([-/.])\d{1,2}\2\d{1,2}(?![\w-]|[.,]\d)"),
    re.compile(r"(?<![\w.,+-])\d{1,2}([-/.])\d{1,2}\1(?P<year>\d{4})(?![\w-]|[.,]\d)"),
)


def _iter_date_year_tokens(text: Any):
    """Complete 4-digit year components of date tokens, as unsigned, currency-free integers."""
    source = str(text or "")
    for rx in _DATE_YEAR_RES:
        for match in rx.finditer(source):
            yield _NumericValue(Decimal(match.group("year")), False, None), match.start("year"), match.end("year")


def _numeric_in_text(value: _NumericValue, text: str) -> bool:
    """True when a complete numeric token in text is the same quantity with a compatible currency."""
    if any(got.value == value.value and _currency_compatible(value.currency, got.currency)
           for got, _start, _end in _iter_numeric_tokens(text)):
        return True
    return _year_value(value) and any(got.value == value.value for got, _s, _e in _iter_date_year_tokens(text))


def _numeric_in_evidence_page(value: _NumericValue, evidence: dict) -> tuple[bool, str | None]:
    """Indexed O(1) numeric lookup + excerpt on one evidence page, built lazily once per page."""
    index = evidence.get("_numeric_index")
    if index is None:
        raw_text = str(evidence.get("text_raw") or evidence["text"])
        folded_text = evidence["text"]
        num_map: dict[Decimal, list[tuple[str | None, str]]] = {}
        for got, start, end in _iter_numeric_tokens(folded_text):
            bucket = num_map.setdefault(got.value, [])
            if not any(cur == got.currency for cur, _ex in bucket):
                bucket.append((got.currency, folded_text[start:end].strip()))
        years: dict[Decimal, str] = {}
        for got, start, end in _iter_date_year_tokens(folded_text):
            years.setdefault(got.value, folded_text[start:end].strip())
        # Keep raw-case excerpts for small pages where raw scan is cheap.
        if len(raw_text) <= 20000:
            raw_map: dict[tuple[Decimal, str | None], str] = {}
            for got, start, end in _iter_numeric_tokens(raw_text):
                raw_map.setdefault((got.value, got.currency), raw_text[start:end].strip())
            for val_dec, entries in num_map.items():
                for idx, (cur, ex) in enumerate(entries):
                    if (val_dec, cur) in raw_map:
                        entries[idx] = (cur, raw_map[(val_dec, cur)])
        evidence["_numeric_index"] = num_map
        evidence["_year_index"] = years
        index = num_map
    entries = index.get(value.value)
    if entries:
        for found_cur, excerpt in entries:
            if _currency_compatible(value.currency, found_cur):
                return True, excerpt
    if _year_value(value) and value.value in evidence["_year_index"]:
        return True, evidence["_year_index"][value.value]
    return False, None


def _year_value(value: _NumericValue) -> bool:
    return (value.currency is None and not value.has_decimal_point and value.value == value.value.to_integral_value()
            and 1000 <= value.value <= 2999)


def _url_like(value: str) -> bool:
    value = value.strip()
    if not value or any(ch.isspace() for ch in value):
        return False
    if value.lower().startswith(("http://", "https://")) or value.startswith(("/", "./", "../", "?", "#")):
        return True
    path = value.split("?", 1)[0].split("#", 1)[0]
    if re.search(r"\.(?:html?|php|aspx?|jsp|shtml|pdf)$", path):
        return True
    return "/" in value


def _url_value_forms(value: str, page_url: str | None) -> set[str]:
    if not _url_like(value):
        return set()
    absolute = value.lower().startswith(("http://", "https://")) or value.startswith("//")
    return normalize_hrefs([["", value]], page_url, include_path=not absolute)


def _visible_url_claim(value: Any) -> bool:
    """Whether a scalar is a URL claim rather than ordinary slash-containing text.

    This intentionally excludes plain dates such as 10/12/2026 while covering absolute URLs, root/relative URL
    references, fragments, queries and path-like references. URL claims are never grounded as substrings of
    longer displayed URLs.
    """
    if not isinstance(value, str) or not _url_like(value):
        return False
    text = value.strip()
    lower = text.lower()
    if lower.startswith(("http://", "https://")) or text.startswith(("//", "/", "./", "../", "?", "#")):
        return True
    path = text.split("?", 1)[0].split("#", 1)[0]
    if re.fullmatch(r"\d{1,4}(?:/\d{1,4}){1,3}", path):
        return False
    if re.search(r"\.(?:html?|php|aspx?|jsp|shtml|pdf)$", path, re.I):
        return True
    return "/" in text and bool(re.search(r"[A-Za-z%]", text))


def _visible_url_tokens(text: Any) -> list[str]:
    """Complete whitespace-delimited URL tokens in visible text, preserving case.

    A token is never cut apart: `#Manual` stays `#Manual` and `/list?p=20` stays `/list?p=20`, so a shorter
    claim cannot match inside either one. Edge punctuation added by prose is ignored; a genuinely ambiguous
    token simply fails closed.
    """
    out, seen = [], set()
    for raw in re.split(r"\s+", str(text or "")):
        token = raw.strip("\"'`<>()[]{}").rstrip(".,;:!?").strip("\"'`<>()[]{}")
        if token and _visible_url_claim(token) and token not in seen:
            seen.add(token)
            out.append(token)
    return out


def _visible_url_text_match(claim: str, raw_text: Any, page_url: str | None) -> bool:
    """Whether a URL claim exactly matches a complete visible URL token on this page.

    Visible-text matching is stricter than captured-href matching: a fragment is part of the complete displayed
    URL, never an incidental suffix. Resolution still lets a relative token and its absolute claim compare equal.
    """
    text = claim.strip()
    tokens = _visible_url_tokens(raw_text)
    if any(token == text for token in tokens):
        return True
    claimed = _resolved_url_key(claim, page_url)
    if claimed is None:
        return False
    return any(claimed == _resolved_url_key(token, page_url) for token in tokens)


GROUNDING_NOTE_MAX_ITEMS = 120
GROUNDING_NOTE_MAX_CHARS = 200
PAGE_EVIDENCE_EXCERPT_MAX_ITEMS = 40
PAGE_EVIDENCE_EXCERPT_MAX_CHARS = 300
_PARSE_UNSET = object()
_JSON_MISSING = object()


def _folded_strings(values: Any) -> set[str]:
    if isinstance(values, str):
        values = (values,)
    if not isinstance(values, (list, tuple, set, frozenset)):
        return set()
    return {folded for value in values if isinstance(value, str) and (folded := fold_text(value))}


def _clip_note(text: Any) -> str:
    note = " ".join(str(text or "").split())
    if len(note) > GROUNDING_NOTE_MAX_CHARS:
        note = note[:GROUNDING_NOTE_MAX_CHARS - 3].rstrip() + "..."
    return note


def _grounding_note(context: str, detail: str) -> str:
    return _clip_note(f"{context}: {detail}" if context else detail)


def _grounding_note_verbatim(context: str, detail: str) -> str:
    """Bounded note that preserves spaces inside explicit json.dumps value boundaries."""
    note = f"{context}: {detail}" if context else detail
    if len(note) > GROUNDING_NOTE_MAX_CHARS:
        note = note[:GROUNDING_NOTE_MAX_CHARS - 3].rstrip() + "..."
    return note


def _append_grounding_note(notes: list[str], note: str | None) -> None:
    if note and note not in notes and len(notes) < GROUNDING_NOTE_MAX_ITEMS:
        notes.append(note)


def _append_page_match(matches_out: list[dict] | None, page: dict, excerpt: Any, source: str) -> None:
    """Record one harness-captured page excerpt for later receipt export (never model-authored text)."""
    if matches_out is None:
        return
    text = " ".join(str(excerpt or "").split())
    if not text:
        return
    if len(text) > PAGE_EVIDENCE_EXCERPT_MAX_CHARS:
        text = text[:PAGE_EVIDENCE_EXCERPT_MAX_CHARS - 3].rstrip() + "..."
    row = {"url": str(page.get("url") or ""), "excerpt": text, "source": source}
    if row not in matches_out:
        matches_out.append(row)


def _host_key(value: Any) -> tuple[str, str]:
    """(host without one leading www., explicit port), matching rt.py's same-site rule."""
    text = str(value or "").strip().split("#", 1)[0]
    netloc = urlsplit(text).netloc.lower() if "://" in text else text.split("/", 1)[0].lower()
    netloc = netloc.rsplit("@", 1)[-1]
    if netloc.startswith("[") and "]" in netloc:
        host, rest = netloc[1:].split("]", 1)
        port = rest[1:] if rest.startswith(":") else ""
    elif ":" in netloc:
        host, port = netloc.rsplit(":", 1)
    else:
        host, port = netloc, ""
    host = host.rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    return host, port


def _same_site_url(url: Any, page_url: Any) -> bool:
    try:
        response = urlsplit(str(url or ""))
        page = urlsplit(str(page_url or ""))
    except ValueError:
        return False
    if response.scheme not in ("http", "https") or not response.netloc:
        return False
    if page.scheme not in ("http", "https") or not page.netloc:
        return False
    return _host_key(response.netloc) == _host_key(page.netloc)


def _json_child_path(path: str, key: Any) -> str:
    if isinstance(key, int):
        return f"{path}[{key}]"
    key_text = str(key)
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key_text):
        return f"{path}.{key_text}"
    return f"{path}[{json.dumps(key_text, ensure_ascii=False)}]"


def _flatten_json_scalars(value: Any, path: str, rows: list[dict], url: str,
                          limit: int = 4000, depth: int = 0) -> None:
    if len(rows) >= limit or depth > 10:
        return
    if isinstance(value, str) or (isinstance(value, (int, float)) and not isinstance(value, bool)):
        text = str(value)
        folded = fold_text(text)
        if folded:
            rows.append({"url": url, "path": path, "value": value, "text": text, "folded": folded})
        return
    if isinstance(value, dict):
        for key, child in value.items():
            _flatten_json_scalars(child, _json_child_path(path, key), rows, url, limit, depth + 1)
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            _flatten_json_scalars(child, f"{path}[{index}]", rows, url, limit, depth + 1)


def _json_value_string_tokens(text: str) -> list[str]:
    """Raw contents of JSON strings in value position (never object keys).

    ``text`` must already have passed ``json.loads``.  In valid JSON an object key is exactly the string
    whose closing quote is followed by ``:``; value strings never are.  Keeping keys out prevents a key's
    raw spelling from laundering itself into value evidence.
    """
    out: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        if text[i] != '"':
            i += 1
            continue
        j = i + 1
        end = -1
        while j < n:
            if text[j] == "\\":
                if j + 1 >= n:
                    return []
                j += 6 if text[j + 1] == "u" else 2
                continue
            if text[j] == '"':
                end = j
                break
            j += 1
        if end < 0:
            return []
        raw = text[i + 1:end]
        k = end + 1
        while k < n and text[k] in " \t\r\n":
            k += 1
        if k >= n or text[k] != ":":
            out.append(raw)
        i = end + 1
    return out


def _flattened_json_strings(value: Any, out: set[str] | None = None) -> set[str]:
    if out is None:
        out = set()
    if isinstance(value, str):
        out.add(value)
    elif isinstance(value, dict):
        for child in value.values():
            _flattened_json_strings(child, out)
    elif isinstance(value, (list, tuple)):
        for child in value:
            _flattened_json_strings(child, out)
    return out


def json_document_string_decodings(document_text: Any) -> dict[str, str]:
    """Map exact raw JSON string contents to their exact ``json.loads`` values for one complete document."""
    if not isinstance(document_text, str):
        return {}
    stripped = document_text.strip()
    if not stripped or stripped[0] not in "[{" or len(stripped) > 1024 * 1024:
        return {}
    try:
        parsed = json.loads(document_text)
    except (TypeError, ValueError, RecursionError):
        return {}
    values = _flattened_json_strings(parsed)
    out: dict[str, str] = {}
    for raw in _json_value_string_tokens(document_text):
        if "\\" not in raw:
            continue
        try:
            decoded = json.loads('"' + raw + '"')
        except (TypeError, ValueError):
            continue
        if decoded in values and raw != decoded:
            out[raw] = decoded
    return out


def decode_json_document_literals(value: Any, document_text: Any) -> Any:
    """Decode output strings only when they are exact raw JSON string tokens in ``document_text``."""
    mapping = json_document_string_decodings(document_text)
    if not mapping:
        return value

    def convert(item: Any) -> Any:
        if isinstance(item, str):
            return mapping.get(item, item)
        if isinstance(item, dict):
            return {key: convert(child) for key, child in item.items()}
        if isinstance(item, list):
            return [convert(child) for child in item]
        if isinstance(item, tuple):
            return tuple(convert(child) for child in item)
        return item

    return convert(value)


def json_document_scalars(document_text: Any, page_url: str | None) -> list[dict]:
    """Flattened scalar values from one complete JSON document body, decoded by exact json.loads semantics."""
    if not isinstance(document_text, str) or not page_url:
        return []
    stripped = document_text.strip()
    if not stripped or stripped[0] not in "[{" or len(stripped) > 1024 * 1024:
        return []
    try:
        data = json.loads(document_text)
    except (TypeError, ValueError, RecursionError):
        return []
    rows: list[dict] = []
    _flatten_json_scalars(data, "$", rows, str(page_url))
    for row in rows:
        row["kind"] = "json_document_exact_match"
        row["source"] = "json_document"
    return rows


def json_ld_scalars(json_ld: Any, page_url: str | None) -> list[dict]:
    """Flattened scalars from runtime-captured JSON-LD blocks, re-parsed from exact DOM text.

    A captured entry is evidence only when its exact script text parses cleanly and equals the detached
    parsed value recorded by the runtime.  Cross-site or manually inconsistent entries never count.
    """
    if not isinstance(json_ld, (list, tuple)) or not page_url:
        return []
    rows: list[dict] = []
    for entry in json_ld:
        if not isinstance(entry, dict):
            continue
        url = entry.get("url")
        text = entry.get("text")
        if not isinstance(url, str) or not _same_site_url(url, page_url) or not isinstance(text, str):
            continue
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError, RecursionError):
            continue
        recorded = entry.get("json", _JSON_MISSING)
        if recorded is not _JSON_MISSING and recorded != parsed:
            continue
        before = len(rows)
        _flatten_json_scalars(parsed, "$", rows, url)
        for row in rows[before:]:
            row["kind"] = "json_ld_exact_match"
            row["source"] = "json_ld"
            row["selector"] = str(entry.get("selector") or "")
    return rows


def network_json_scalars(network_json: Any, page_url: str | None) -> list[dict]:
    """Flattened scalar values from captured same-site JSON response bodies, with response provenance."""
    if not isinstance(network_json, (list, tuple)) or not page_url:
        return []
    rows: list[dict] = []
    for entry in network_json:
        if not isinstance(entry, dict):
            continue
        url = entry.get("url")
        if not isinstance(url, str) or not _same_site_url(url, page_url):
            continue
        data = entry.get("json", _JSON_MISSING)
        if data is _JSON_MISSING and isinstance(entry.get("text"), str):
            try:
                data = json.loads(entry["text"])
            except (TypeError, ValueError):
                continue
        if data is not _JSON_MISSING:
            before = len(rows)
            _flatten_json_scalars(data, "$", rows, url)
            for row in rows[before:]:
                row["kind"] = "json_exact_match"
                row["source"] = "network_json"
    return rows


def _network_json_row(text: str, rows: list[dict], page_url: str | None = None) -> dict | None:
    folded = fold_text(text)
    if not folded:
        return None
    parsed_number = _parse_numeric_value(text)
    url_claim = parsed_number is None and _visible_url_claim(text)
    for row in rows:
        haystack = row.get("folded") or ""
        if parsed_number is not None:
            if _numeric_in_text(parsed_number, haystack):
                return row
        elif url_claim:
            if _url_values_equal(text, row.get("text"), page_url):  # case-preserving path/query/fragment
                return row
        elif isinstance(row.get("value"), str) and row.get("value") == text:
            # JSON string grounding is byte-for-byte exact after parsing: case and trailing whitespace are data.
            return row
    return None


def network_json_grounding(value: Any, network_json: Any, page_url: str | None) -> dict | None:
    """The first same-site JSON scalar grounding `value`, or None (cross-site captures never count)."""
    return _network_json_row(str(value), network_json_scalars(network_json, page_url), page_url)


def _json_visible(value: Any) -> str:
    """A JSON string/number spelling with explicit string boundaries for verifier notes."""
    return json.dumps(value, ensure_ascii=False)


def _append_json_exact_match(matches_out: list[dict] | None, row: dict, context: str) -> None:
    """Record deterministic parsed-JSON provenance for an exact string scalar match."""
    if matches_out is None or len(matches_out) >= PAGE_EVIDENCE_EXCERPT_MAX_ITEMS:
        return
    if not isinstance(row.get("value"), str):
        return
    entry = {"kind": str(row.get("kind") or "json_exact_match"), "context": context,
             "url": row.get("url") or "", "path": row.get("path") or "$", "value": row["value"]}
    if row.get("selector"):
        entry["selector"] = row["selector"]
    if entry not in matches_out:
        matches_out.append(entry)


_LITERAL_UNICODE_RE = re.compile(r"\\u([0-9a-fA-F]{4})")


def decode_literal_unicode_escapes(text: str) -> str:
    """Decode literal ``\\uXXXX`` text (including surrogate pairs) without touching other characters."""
    raw = _LITERAL_UNICODE_RE.sub(lambda m: chr(int(m.group(1), 16)), str(text))
    try:
        return raw.encode("utf-16-le", "surrogatepass").decode("utf-16-le")
    except UnicodeError:
        return raw


def _iter_answer_strings(answer: Any, path: str = "$"):
    if isinstance(answer, str):
        yield path, answer
    elif isinstance(answer, dict):
        for key, value in answer.items():
            yield from _iter_answer_strings(value, _json_child_path(path, key))
    elif isinstance(answer, (list, tuple)):
        for index, value in enumerate(answer):
            yield from _iter_answer_strings(value, f"{path}[{index}]")


def literal_unicode_escape_mismatch(answer: Any, page_text: Any, network_json: Any = None,
                                    page_url: str | None = None) -> str | None:
    """Fail-closed message for literal ``\\uXXXX`` corruption when decoded evidence exists.

    A genuine page value may itself contain backslash-u text.  This therefore refuses only when the fully
    decoded answer string is demonstrably present in the captured page text or exactly in a same-site parsed
    JSON string; the message names both spellings so a repair can copy the decoded value.
    """
    rows = (network_json_scalars(network_json, page_url)
            + json_document_scalars(page_text, page_url))
    folded_page = fold_text(page_text)
    for path, text in _iter_answer_strings(answer):
        if not _LITERAL_UNICODE_RE.search(text):
            continue
        decoded = decode_literal_unicode_escapes(text)
        if decoded == text:
            continue
        row = next((row for row in rows if isinstance(row.get("value"), str) and row["value"] == decoded), None)
        if row is not None:
            source = f"same-site JSON response {row['url']} at {row['path']}"
        elif fold_text(decoded) and fold_text(decoded) in folded_page:
            source = "captured page text"
        else:
            continue
        return (f"unicode_escape_mismatch at {path}: answer string {_json_visible(text)} contains literal "
                f"\\uXXXX text; decoded form {_json_visible(decoded)} is present in {source}")
    return None


def _excerpt_around(text: Any, start: int, end: int, width: int = 70) -> str:
    raw = str(text or "")
    start = max(0, start - width)
    end = min(len(raw), end + width)
    snippet = " ".join(raw[start:end].split())
    return ("..." if start else "") + snippet + ("..." if end < len(raw) else "")


def _text_excerpt(text: Any, needle: Any) -> str:
    raw = str(text or "")
    needle_text = str(needle or "")
    index = raw.casefold().find(needle_text.casefold()) if needle_text else -1
    if index >= 0:
        return _excerpt_around(raw, index, index + len(needle_text))
    flat = " ".join(raw.split())
    folded_needle = fold_text(needle_text)
    index = flat.casefold().find(folded_needle) if folded_needle else -1
    if index >= 0:
        return _excerpt_around(flat, index, index + len(folded_needle))
    return " ".join(raw.split())[:160]


def _numeric_excerpt(value: _NumericValue, text: Any) -> str:
    raw = str(text or "")
    for source in (raw, fold_text(raw)):
        for got, start, end in _iter_numeric_tokens(source):
            if got.value == value.value and _currency_compatible(value.currency, got.currency):
                return _excerpt_around(source, start, end)
        if _year_value(value):
            for got, start, end in _iter_date_year_tokens(source):
                if got.value == value.value:
                    return _excerpt_around(source, start, end)
    return ""


def _link_text_href(link: Any) -> tuple[str, str | None]:
    if isinstance(link, str):
        return "", link
    if isinstance(link, (list, tuple)) and len(link) >= 2:
        href = link[1] if isinstance(link[1], str) else None
        return str(link[0] or ""), href
    if isinstance(link, dict):
        href = link.get("href")
        return str(link.get("text") or link.get("label") or ""), href if isinstance(href, str) else None
    return "", None


def _attribute_detail_parts(item: Any) -> tuple[str, str, str] | None:
    if isinstance(item, dict):
        tag, name, value = item.get("tag"), item.get("name") or item.get("attribute"), item.get("value")
    elif isinstance(item, (list, tuple)) and len(item) >= 3:
        tag, name, value = item[0], item[1], item[2]
    else:
        return None
    if not all(isinstance(part, str) for part in (tag, name, value)) or not value.strip():
        return None
    return tag.strip().lower() or "element", name.strip() or "attribute", value


_LOGIN_PATH_RX = re.compile(r"(?i)(?:/(?:log-?in|sign[-_]?in|signin|login|auth|sso)(?:/|$|\?|\.)"
                            r"|/sessions?/new(?:/|$|\?|\.))")


def _snapshot_url_allowed(url: Any, page_url: str | None, allowed_host: str | None) -> bool:
    """Whether an earlier page snapshot may ground evidence for this step."""
    try:
        parts = urlsplit(str(url or ""))
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not parts.netloc or _LOGIN_PATH_RX.search(parts.path):
        return False
    if allowed_host and str(allowed_host).strip():
        return _host_key(parts.netloc) == _host_key(allowed_host)
    try:
        final = urlsplit(str(page_url or ""))
    except ValueError:
        return False
    if final.scheme in ("http", "https") and final.netloc:
        return _host_key(parts.netloc) == _host_key(final.netloc)
    return True  # direct contract callers without page provenance keep the historical behavior


def _resolved_url_key(value: Any, page_url: str | None) -> tuple | None:
    """Canonical comparison key for a URL resolved against the page carrying its link.

    Scheme and host fold case; path, query and fragment remain case-sensitive. Empty paths are the root path,
    default ports are implicit, and trailing path slashes keep Atlas's established normalization.
    """
    if not isinstance(value, str) or not _url_like(value):
        return None
    try:
        resolved = urljoin(str(page_url or ""), value.strip())
        parts = urlsplit(resolved)
        port = parts.port
    except (ValueError, TypeError):
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    scheme = parts.scheme.lower()
    if port is None:
        port = 443 if scheme == "https" else 80
    path = parts.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/") or "/"
    return scheme, parts.hostname.rstrip(".").lower(), port, path, parts.query, parts.fragment


def _resolved_url_keys_match(claimed: tuple | None, captured: tuple | None) -> bool:
    """Compare resolved keys. A claimed fragment is exact; no claimed fragment ignores the href's fragment."""
    if claimed is None or captured is None or claimed[:5] != captured[:5]:
        return False
    claimed_fragment = claimed[5] if len(claimed) > 5 else ""
    captured_fragment = captured[5] if len(captured) > 5 else ""
    return not claimed_fragment or claimed_fragment == captured_fragment



def _path_parts(path: str) -> str:
    path = path or "/"
    return path.rstrip("/") or "/" if len(path) > 1 and path.endswith("/") else path


def _root_relative_url_key(value: Any) -> tuple | None:
    """Case-preserving path/query/fragment key for a root-relative URL claim."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text.startswith("/") or text.startswith("//"):
        return None
    try:
        parts = urlsplit(text)
    except ValueError:
        return None
    return _path_parts(parts.path), parts.query, parts.fragment


def _captured_path_url_key(href: Any) -> tuple | None:
    """Path/query/fragment of a captured href, whether the browser stored it absolute or root-relative."""
    direct = _root_relative_url_key(href)
    if direct is not None:
        return direct
    resolved = _resolved_url_key(href, None)
    if resolved is None:
        return None
    return resolved[3], resolved[4], resolved[5]


def _path_url_keys_match(claimed: tuple | None, captured: tuple | None) -> bool:
    if claimed is None or captured is None or claimed[:2] != captured[:2]:
        return False
    return not claimed[2] or claimed[2] == captured[2]


def _build_evidence_pages(page_text: Any, final_links: list | None, final_title: Any,
                          page_url: str | None, attribute_values: Any, attribute_details: Any,
                          page_snapshots: Any, page_snapshots_truncated: bool,
                          allowed_host: str | None = None, pre_blocks: Any = None) -> list[dict]:
    pages = []

    def add_page(url: str, text: Any, title: Any, links: Any, attrs: Any, details: Any, final: bool) -> None:
        link_rows = []
        hrefs = set()
        for link in links or []:
            link_text, href = _link_text_href(link)
            if not href:
                continue
            forms = normalize_hrefs([link], url or None)
            if not forms:
                continue
            hrefs |= forms
            link_rows.append({"text": link_text, "href": href, "forms": forms,
                              "resolved": _resolved_url_key(href, url or None)})
        detail_rows = []
        attr_values = _folded_strings(attrs)
        attrs_raw = _raw_strings(attrs)
        for item in details or []:
            parts = _attribute_detail_parts(item)
            if parts is None:
                continue
            tag, name, value = parts
            detail_rows.append({"tag": tag, "name": name, "value": value, "folded": fold_text(value)})
            attr_values.add(fold_text(value))
            attrs_raw.append(value)
        pages.append({
            "url": str(url or ""), "text": fold_text(text), "text_raw": str(text or ""),
            "title": fold_text(title), "title_raw": str(title or ""), "hrefs": hrefs,
            "link_rows": link_rows, "attrs": attr_values, "attrs_raw": attrs_raw, "attribute_details": detail_rows,
            "final": final,
        })

    final_url = str(page_url or "")
    add_page(final_url, page_text, final_title, final_links, attribute_values, attribute_details, True)
    if not page_snapshots_truncated and isinstance(page_snapshots, (list, tuple)):
        for snapshot in page_snapshots:
            if (not isinstance(snapshot, dict) or snapshot.get("truncated")
                    or not _snapshot_url_allowed(snapshot.get("url"), final_url, allowed_host)):
                continue
            attrs = (snapshot.get("attributes") if snapshot.get("attributes") is not None else
                     snapshot.get("attrs", snapshot.get("attribute_values")))
            details = (snapshot.get("attribute_details") if snapshot.get("attribute_details") is not None
                       else snapshot.get("attr_details"))
            links = snapshot.get("links") if snapshot.get("links") is not None else snapshot.get("hrefs")
            add_page(str(snapshot.get("url") or ""), snapshot.get("text") or snapshot.get("page_text") or "",
                     snapshot.get("title") or "", links, attrs, details, False)
    if isinstance(pre_blocks, (list, tuple)):
        final_key = str(final_url or "").split("#", 1)[0].rstrip("/")
        for entry in pre_blocks[:20]:
            if not isinstance(entry, dict):
                continue
            url = str(entry.get("url") or "")
            text = entry.get("text")
            if not url or not isinstance(text, str) or not text or not _same_site_url(url, final_url):
                continue
            is_final = url.split("#", 1)[0].rstrip("/") == final_key
            add_page(url, text, "", [], [], [], is_final)
    return pages


_FILENAME_EXTENSION_RE = re.compile(
    r"\.(?:tar\.(?:gz|bz2|xz|zst|lz4|lzma)|tgz|tbz2?|txz|zip|whl|deb|rpm|tar|gz|bz2|xz|zst|"
    r"7z|rar|jar|war|ear|egg|apk|msi|dmg|iso|exe|pdf|txt|asc|sig|sign|sha(?:1|256|512)?|md5|csv|json|xml|yaml|yml|md)$",
    re.I,
)


def _filename_scalar(value: Any) -> bool:
    """Whether a scalar has the shape of one filename (not a path or URL)."""
    if not isinstance(value, str):
        return False
    text = value.strip()
    return bool(text and text == value and not any(ch in text for ch in "/\\?#")
                and _FILENAME_EXTENSION_RE.search(text))


def _decoded_link_basename(href: Any) -> str:
    """URL-decoded terminal path segment of one captured href, or empty when it has no filename."""
    if not isinstance(href, str) or not href.strip():
        return ""
    try:
        path = urlsplit(href.strip()).path
        basename = path.rsplit("/", 1)[-1] if path and not path.endswith("/") else ""
        return unquote(basename, errors="strict") if basename else ""
    except (ValueError, UnicodeDecodeError):
        return ""


def _url_origin_key(url: Any, base_url: str | None = None) -> tuple[str, str] | None:
    """Normalized (scheme, netloc) origin for a URL (resolved against base_url when relative)."""
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        resolved = urljoin(base_url, url.strip()) if base_url else url.strip()
        parts = urlsplit(resolved)
        if not parts.scheme or not parts.netloc:
            return None
        return parts.scheme.casefold(), parts.netloc.casefold()
    except ValueError:
        return None


def _url_values_equal(claim: str, raw: Any, base_url: str | None) -> bool:
    """A URL claim equals one captured raw value: the same string, or the same resolved URL. Scheme and host
    fold case; path, query and fragment never do, so `/sku/AB` evidence cannot ground `/sku/ab`."""
    if not isinstance(raw, str):
        return False
    value = " ".join(raw.split())
    text = claim.strip()
    if not value:
        return False
    if value == text:
        return True
    claimed = _resolved_url_key(text, base_url)
    return claimed is not None and claimed == _resolved_url_key(value, base_url)


def _raw_strings(values: Any) -> list[str]:
    if isinstance(values, str):
        values = (values,)
    if not isinstance(values, (list, tuple, set, frozenset)):
        return []
    return [value for value in values if isinstance(value, str) and value.strip()]


def _value_grounding_in_pages(text: str, evidence_pages: list[dict], downloads: set[str], quotes: set[str],
                              context: str, network_rows: list[dict] | None = None,
                              parsed_number: Any = _PARSE_UNSET, raw_downloads: Any = None,
                              raw_quotes: Any = None, matches_out: list[dict] | None = None,
                              json_matches_out: list[dict] | None = None,
                              need_note: bool = True) -> tuple[bool, str | None]:
    """Ground one scalar and, when the verifier cannot see that source directly, explain it.

    A URL claim is compared case-preserving against EVERY source (visible text, hrefs, attributes, input values,
    titles, snapshots, JSON, downloads and evidence quotes). Folded-only download/quote sets never ground one;
    callers pass their raw values as raw_downloads/raw_quotes."""
    folded = fold_text(text)
    if not folded:
        return False, None
    whitespace_sensitive = text != text.strip() or re.search(r"\s{2,}", text) is not None
    folded_case = text.casefold() if whitespace_sensitive else ""
    if parsed_number is _PARSE_UNSET:
        parsed_number = _parse_numeric_value(text)
    url_claim = parsed_number is None and _visible_url_claim(text)
    final_base = next((page["url"] for page in evidence_pages if page.get("final")), "") or None

    def exact_json_result(row: dict) -> tuple[bool, str | None]:
        _append_json_exact_match(json_matches_out, row, context)
        shown = _json_visible(row["value"])
        return True, _grounding_note_verbatim(
            context,
            f'{str(row.get("kind") or "json_exact_match")}: answer value {shown} exactly equals the parsed JSON string at {row["path"]} '
            f'in same-site JSON evidence {row["url"]}')

    exact_json = next((row for row in (network_rows or [])
                       if isinstance(row.get("value"), str) and row["value"] == text), None)
    if exact_json is not None and " ".join(text.split()) != text:
        # Rendered text collapses whitespace, so only the parsed JSON scalar can prove leading/trailing or
        # repeated whitespace. Prefer that deterministic evidence over a whitespace-insensitive page match.
        return exact_json_result(exact_json)
    if url_claim:
        if any(_url_values_equal(text, raw, final_base)
               for raw in _raw_strings(raw_downloads) + _raw_strings(raw_quotes)):
            return True, None
    elif folded in downloads or folded in quotes:
        return True, None

    for evidence in evidence_pages:
        where = evidence["url"] or "the final page"
        indexed_num_excerpt: str | None = None
        if parsed_number is not None:
            text_hit, indexed_num_excerpt = _numeric_in_evidence_page(parsed_number, evidence)
        elif url_claim:
            text_hit = _visible_url_text_match(text, evidence["text_raw"], evidence["url"] or None)
        elif whitespace_sensitive:
            # Fixed-width/preformatted whitespace is data. A folded page-text match can verify ordinary
            # rendered text, but never a value whose leading/trailing or repeated spaces are significant.
            text_hit = folded_case in evidence["text_raw"].casefold()
        elif folded in ("true", "false", "yes", "no"):
            text_hit = re.search(rf"(?<!\w){re.escape(folded)}(?!\w)", evidence["text"]) is not None
        else:
            text_hit = folded in evidence["text"]
        if text_hit:
            if parsed_number is not None:
                if matches_out is None and not need_note:
                    return True, None
                excerpt = indexed_num_excerpt or _numeric_excerpt(parsed_number, evidence["text_raw"]) or str(text)
                _append_page_match(matches_out, evidence, excerpt, "text")
                return True, _grounding_note(context, f'numeric value {text!r} matched "{excerpt}" on page {where}')
            if matches_out is None and (evidence["final"] or not need_note):
                return True, None
            excerpt = _text_excerpt(evidence["text_raw"], text)
            _append_page_match(matches_out, evidence, excerpt, "text")
            if not evidence["final"]:
                return True, _grounding_note(
                    context, f'value appeared in text on earlier visited page {where}; excerpt "{excerpt}"')
            return True, None

        base = evidence["url"] or None
        title_hit = (_url_values_equal(text, evidence["title_raw"], base) if url_claim
                     else folded == evidence["title"])
        if title_hit:
            excerpt = _text_excerpt(evidence["title_raw"], text)
            _append_page_match(matches_out, evidence, excerpt, "title")
            if evidence["final"]:
                return True, None
            return True, _grounding_note(
                context, f'value appeared in the title of earlier visited page {where}; excerpt "{excerpt}"')

        if url_claim:
            attr_raw = next((raw for raw in evidence["attrs_raw"] if _url_values_equal(text, raw, base)), None)
            detail = next((item for item in evidence["attribute_details"]
                           if _url_values_equal(text, item["value"], base)), None)
        else:
            attr_raw = next((raw for raw in evidence["attrs_raw"] if fold_text(raw) == folded), None)
            detail = next((item for item in evidence["attribute_details"] if item["folded"] == folded), None)
        if attr_raw is not None or detail is not None:
            observed_attr = detail["value"] if detail else attr_raw
            if detail:
                source = f'<{detail["tag"]} {detail["name"]}="{detail["value"]}">'
            else:
                source = f'attribute value "{observed_attr}"'
            _append_page_match(matches_out, evidence, observed_attr, "attribute")
            return True, _grounding_note(context, f"{source} on page {where}")

        if evidence["final"] and not url_claim and _filename_scalar(text):
            page_origin = _url_origin_key(evidence["url"]) if evidence["url"] else None

            def _same_origin_or_relative_href(href: Any) -> bool:
                if not isinstance(href, str) or not href.strip():
                    return False
                if page_origin is not None:
                    return _url_origin_key(href, evidence["url"]) == page_origin
                # Without a page URL we cannot verify any scheme or netloc (including protocol-relative //host/...).
                stripped = href.strip()
                if stripped.startswith("//"):
                    return False
                parts = urlsplit(stripped)
                return not parts.scheme and not parts.netloc

            filename_link = next(
                (row for row in evidence["link_rows"]
                 if _decoded_link_basename(row.get("href")) == text
                 and _same_origin_or_relative_href(row.get("href"))),
                None,
            )
            if filename_link is not None:
                link_text = filename_link["text"] or "(no visible link text)"
                basename = _decoded_link_basename(filename_link.get("href"))
                _append_page_match(matches_out, evidence, f'{link_text} {filename_link["href"]}', "link")
                return True, _grounding_note(
                    context,
                    f'captured href "{filename_link["href"]}" has exact URL-decoded basename "{basename}" '
                    f'for link text "{link_text}" on page {where}')

        claimed_url = _resolved_url_key(text, evidence["url"] or None)
        link = (next((row for row in evidence["link_rows"]
                      if _resolved_url_keys_match(claimed_url, row.get("resolved"))), None)
                if claimed_url is not None else None)
        if link is None and claimed_url is None:
            # Direct contract callers often have the captured absolute href but no page URL. A root-relative
            # claim is still exactly evidenced by the same path/query on that captured link (case preserved).
            # With page provenance the resolved comparison above is authoritative, so a same-path link on another
            # host can never smuggle in through this fallback.
            claimed_path = _root_relative_url_key(text)
            if claimed_path is not None:
                link = next((row for row in evidence["link_rows"]
                             if _path_url_keys_match(claimed_path, _captured_path_url_key(row.get("href")))), None)
        if link is not None:
            link_text = link["text"] or "(no visible link text)"
            _append_page_match(matches_out, evidence, f'{link_text} {link["href"]}', "link")
            return True, _grounding_note(
                context, f'captured href "{link["href"]}" is the href of link text "{link_text}" on page {where}')

    row = _network_json_row(text, network_rows or [], final_base)
    if row is not None:
        if isinstance(row.get("value"), str) and row["value"] == text:
            return exact_json_result(row)
        if parsed_number is not None:
            excerpt = _numeric_excerpt(parsed_number, row["text"]) or str(row["value"])
        else:
            excerpt = _text_excerpt(row["text"], text)
        return True, _grounding_note(
            context, f'value observed in same-site JSON response {row["url"]} at {row["path"]}; excerpt "{excerpt}"')
    return False, None


def boolean_literal_grounded(value: Any, page_text: Any) -> bool:
    """Whether a JSON bool has a conservative literal token on the page.

    Only the standalone literals true/false and yes/no count. Phrases such as "in stock" or "unavailable"
    are domain-specific interpretations, not boolean literals, so they never ground a bool here.
    """
    if not isinstance(value, bool):
        return False
    tokens = ("true", "yes") if value else ("false", "no")
    folded = fold_text(page_text)
    return any(re.search(rf"(?<!\w){re.escape(token)}(?!\w)", folded) for token in tokens)


def validate_value_grounding(value: Any, page_text_folded: str, final_links: list | None = None,
                             final_title_folded: str = "", download_vals: set[str] | None = None,
                             evidence_quotes: set[str] | None = None, schema: dict | None = None,
                             page_url: str | None = None, attribute_values: Any = None,
                             attribute_details: Any = None, page_snapshots: Any = None,
                             page_snapshots_truncated: bool = False, network_json: Any = None,
                             allowed_host: str | None = None, raw_download_vals: Any = None,
                             raw_evidence_quotes: Any = None, context: str = "value",
                             json_matches_out: list[dict] | None = None,
                             json_ld: Any = None, pre_blocks: Any = None) -> tuple[bool, str | None]:
    """Ground one scalar against the same captured evidence as record fields.

    Returns (grounded, verifier note). The note is present only for evidence the verifier does not see in the
    final page text itself (attributes, link hrefs, earlier pages, numeric formatting, or same-site JSON)."""
    del schema  # scalar object fields use the caller's schema only for coercion, not for grounding shape
    pages = _build_evidence_pages(page_text_folded, final_links, final_title_folded, page_url,
                                  attribute_values, attribute_details, page_snapshots, page_snapshots_truncated,
                                  allowed_host=allowed_host, pre_blocks=pre_blocks)
    downloads = {fold_text(value) for value in (download_vals or set()) if fold_text(value)}
    quotes = {fold_text(value) for value in (evidence_quotes or set()) if fold_text(value)}
    rows = (network_json_scalars(network_json, page_url)
            + json_document_scalars(page_text_folded, page_url)
            + json_ld_scalars(json_ld, page_url))
    return _value_grounding_in_pages(str(value), pages, downloads, quotes, context, rows,
                                     raw_downloads=raw_download_vals, raw_quotes=raw_evidence_quotes,
                                     json_matches_out=json_matches_out)


_STRICT_INTEGER_TEXT_RE = re.compile(r"[+-]?\d+")
_STRICT_NUMBER_TEXT_RE = re.compile(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?")
_NUMERIC_EXPONENT_RE = re.compile(r"[eE][+-]?(\d+)")
_MAX_NUMERIC_COERCE_EXPONENT = 300


def _numeric_exponent_within_coercion_bound(text: str) -> bool:
    """Whether a numeric string's scientific-notation exponent is small enough to expand safely."""
    match = _NUMERIC_EXPONENT_RE.search(text.strip())
    if not match:
        return True
    digits = match.group(1).lstrip("0")
    return len(digits) <= len(str(_MAX_NUMERIC_COERCE_EXPONENT)) and int(digits or "0") <= _MAX_NUMERIC_COERCE_EXPONENT


def coerce_scalar_schema_value(answer: Any, output_schema: dict | None) -> Any:
    """Strictly coerce a verbatim string scalar when the top-level scalar schema asks for a typed value.

    Only complete integer/number tokens and the exact boolean spellings ``true``/``false`` (case-insensitive,
    optionally surrounded by whitespace) are converted.  Strings accepted directly by a string-typed union,
    partial numeric text, yes/no booleans, non-finite numbers and every non-string value are returned unchanged
    so ordinary schema validation still rejects them.
    """
    if not isinstance(answer, str) or not isinstance(output_schema, dict):
        return answer
    kinds = set(_output_schema_scalar_types(output_schema))
    if "string" in kinds:
        return answer
    text = answer.strip()
    token = text.casefold()
    if "boolean" in kinds:
        if token == "true":
            return True
        if token == "false":
            return False
    if "integer" in kinds and _STRICT_INTEGER_TEXT_RE.fullmatch(text):
        try:
            return int(text)
        except ValueError:
            return answer
    if "number" in kinds and _STRICT_NUMBER_TEXT_RE.fullmatch(text):
        if not _numeric_exponent_within_coercion_bound(text):
            return answer
        # Integer-shaped tokens are exact Python ints, even outside float64's safe-integer range; JSON
        # Schema's "number" accepts ints and a float conversion would silently round them.
        if _STRICT_INTEGER_TEXT_RE.fullmatch(text):
            try:
                return int(text)
            except ValueError:
                return answer
        try:
            parsed = Decimal(text)
        except InvalidOperation:
            parsed = None
        if parsed is not None and parsed.is_finite() and parsed == parsed.to_integral_value():
            try:
                if parsed.adjusted() < 1024:  # do not allocate a gigantic int from a huge positive exponent
                    return int(parsed)
            except (ValueError, OverflowError):
                return answer
        try:
            coerced = float(text)
        except ValueError:
            return answer
        if not math.isfinite(coerced):
            return answer
        return coerced
    return answer


def coerce_records_schema_types(records: Any, schema: dict | None) -> Any:
    """Coerce grounded numeric strings to the schema's number/integer types, in place.

    Works on a list of record dicts or on one object answer. Non-numeric strings, fractional values for integer
    fields, and values that cannot be represented as finite JSON numbers are left unchanged so the verifier
    still rejects the type mismatch.
    """
    types = schema_field_types(schema)
    if isinstance(records, dict):
        rows = [records]
    elif isinstance(records, list):
        rows = records
    else:
        return records
    if not types:
        return records
    for record in rows:
        if not isinstance(record, dict):
            continue
        for name, kind in types.items():
            if not isinstance(record.get(name), str):
                continue
            if kind == "boolean":
                token = fold_text(record[name])
                if token in ("true", "yes"):
                    record[name] = True
                elif token in ("false", "no"):
                    record[name] = False
                continue
            if kind not in {"number", "integer"}:
                continue
            if not _numeric_exponent_within_coercion_bound(record[name]):
                continue
            parsed = _parse_numeric_value(record[name])
            if parsed is None:
                continue
            value = parsed.value
            integral = value == value.to_integral_value()
            if kind == "integer":
                if integral:
                    record[name] = int(value)
                continue
            if integral:
                record[name] = int(value)
                continue
            coerced = float(value)
            if math.isfinite(coerced):
                record[name] = coerced
    return records


def _boolean_tokens(value: bool) -> tuple[str, ...]:
    return ("true", "yes") if value else ("false", "no")


def _control_state_value(control: Any) -> bool | None:
    """Explicit checked/unchecked state from either a structured control capture or a state string."""
    if isinstance(control, dict):
        for key in ("checked", "selected", "pressed"):
            if isinstance(control.get(key), bool):
                return control[key]
        for key in ("aria-checked", "aria_checked", "ariaChecked", "aria-pressed", "aria_pressed", "state"):
            token = fold_text(control.get(key))
            if token in ("true", "checked", "on", "yes"):
                return True
            if token in ("false", "unchecked", "off", "no"):
                return False
    elif isinstance(control, (list, tuple)):
        if len(control) > 10 and isinstance(control[10], bool):  # mutation-control capture: checked state
            return control[10]
        if len(control) > 7:  # aria-checked in the same capture shape
            token = fold_text(control[7])
            if token in ("true", "checked"):
                return True
            if token in ("false", "unchecked"):
                return False
    elif isinstance(control, str):
        text = fold_text(control)
        if re.search(r"(?<!\w)unchecked(?!\w)", text):
            return False
        if re.search(r"(?<!\w)checked(?!\w)", text):
            return True
    return None


def _control_association_text(control: Any) -> str:
    if isinstance(control, dict):
        keys = ("label", "text", "name", "aria-label", "aria_label", "ariaLabel", "title", "value")
        return fold_text(" ".join(str(control.get(key) or "") for key in keys))
    if isinstance(control, (list, tuple)):
        indexes = (3, 4, 11)  # visible text, aria-label and value in mutation-control captures
        return fold_text(" ".join(str(control[index]) for index in indexes if len(control) > index))
    if isinstance(control, str):
        return fold_text(control)
    return ""


def _boolean_association_terms(record: dict, name: str) -> list[str]:
    """Visible row anchors for a record's boolean field: the record's other scalar values."""
    terms = []
    for other, value in record.items():
        if other == name or isinstance(value, bool) or not isinstance(value, (str, int, float)):
            continue
        folded = fold_text(value)
        if len(folded) >= 2:
            terms.append(folded)
    return list(dict.fromkeys(terms))


def _boolean_field_labels(name: Any) -> list[str]:
    """Folded visible labels for a field name: `in_stock`/`inStock`/`in-stock` -> "in stock"."""
    raw = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(name or ""))
    label = fold_text(re.sub(r"[_\-]+", " ", raw))
    return [label] if len(label) >= 2 else []


_BOOLEAN_TOKEN_VALUES = {"true": True, "yes": True, "false": False, "no": False}
_BOOLEAN_TOKEN_RE = r"(true|yes|false|no)"


def _boolean_lines(raw: Any) -> list[str]:
    text = _ZERO_WIDTH_RE.sub("", str(raw or "")).replace("\r\n", "\n").replace("\r", "\n")
    return [line.casefold() for line in text.split("\n")]


def _line_has_term(line: str, terms: list[str]) -> bool:
    flat = fold_text(line)
    return any(re.search(rf"(?<!\w){re.escape(term)}(?!\w)", flat) for term in terms)


def _boolean_pair_values(label: str, lines: list[str], row_terms: list[str]) -> list[bool]:
    """Values in label:value pairs (`Delivery: no`, `Delivery<TAB>no` from a row-header table cell, or a
    definition list's `Delivery` line followed by `no`). Only separators may sit between label and token, so
    `Delivery: no Returns: yes` binds `no` to Delivery and `yes` to Returns, never `yes` to Delivery."""
    words = r"[ \t]+".join(re.escape(w) for w in label.split())
    sep = r"[ \t]*[:=|]?[ \t]*"
    pattern = re.compile(rf"(?<!\w){words}(?!\w){sep}(?:\n{sep})?{_BOOLEAN_TOKEN_RE}(?!\w)")
    values = []
    for i, line in enumerate(lines):
        if row_terms and not _line_has_term(line, row_terms):
            continue
        window = line if i + 1 >= len(lines) or row_terms else line + "\n" + lines[i + 1]
        for match in pattern.finditer(window):
            if match.start() < len(line):
                values.append(_BOOLEAN_TOKEN_VALUES[match.group(1)])
    return values


def _boolean_column_values(label: str, lines: list[str], row_terms: list[str]) -> list[bool]:
    """Values in the cell under a table column header equal to the label (innerText separates cells with tabs).
    With row terms, only the rows that carry the record's other values count."""
    values = []
    column = None
    for line in lines:
        cells = [fold_text(cell) for cell in line.split("\t")]
        if len(cells) < 2:
            column = None if not line.strip() else column
            continue
        if label in cells:
            column = cells.index(label)
            continue
        if column is None or column >= len(cells) or cells[column] not in _BOOLEAN_TOKEN_VALUES:
            continue
        if row_terms and not _line_has_term(line, row_terms):
            continue
        values.append(_BOOLEAN_TOKEN_VALUES[cells[column]])
    return values


def _boolean_control_values(labels: list[str], row_terms: list[str], control_states: Any) -> list[bool]:
    values = []
    if not isinstance(control_states, (list, tuple)):
        return values
    for control in list(control_states)[:200]:
        state = _control_state_value(control)
        if state is None:
            continue
        associated = _control_association_text(control)
        if not any(re.search(rf"(?<!\w){re.escape(label)}(?!\w)", associated) for label in labels):
            continue
        if row_terms and not any(term in associated for term in row_terms):
            continue
        values.append(state)
    return values


def boolean_field_grounded(value: bool, name: Any, page_texts: Any, *, row_terms: list[str] | None = None,
                           control_states: Any = None) -> bool:
    """Whether a boolean is bound to ITS field: a token in the same label:value pair, row-header cell or
    definition list entry as the field's label, a cell under the field's column header, or a control labelled
    with the field. With row terms (a record's other values), only evidence in that record's row counts.
    Any conflicting bound value for the same field rejects; an unbound yes/no elsewhere never grounds."""
    if not isinstance(value, bool):
        return False
    labels = _boolean_field_labels(name)
    if not labels:
        return False
    terms = list(row_terms or [])
    if isinstance(page_texts, (str, bytes)) or not isinstance(page_texts, (list, tuple)):
        page_texts = [page_texts]
    found: list[bool] = []
    for raw in page_texts:
        lines = _boolean_lines(raw)
        for label in labels:
            found += _boolean_pair_values(label, lines, terms)
            found += _boolean_column_values(label, lines, terms)
    found += _boolean_control_values(labels, terms, control_states)
    return bool(found) and all(v is value for v in found)


def boolean_token_value(value: Any) -> bool | None:
    """The boolean a standalone true/false/yes/no string stands for, else None."""
    return _BOOLEAN_TOKEN_VALUES.get(fold_text(value)) if isinstance(value, str) else None


def _boolean_value_grounded(value: bool, record: dict, name: str, evidence_pages: list[dict],
                            control_states: Any = None) -> bool:
    texts = [page.get("text_raw") or page.get("text") or "" for page in evidence_pages]
    return boolean_field_grounded(value, name, texts, row_terms=_boolean_association_terms(record, name),
                                  control_states=control_states)


def validate_records_grounding(records: Any, page_text_folded: str, final_links: list | None = None,
                               final_title_folded: str = "", download_vals: set[str] | None = None,
                               evidence_quotes: set[str] | None = None, schema: dict | None = None,
                               page_url: str | None = None, attribute_values: Any = None,
                               attribute_details: Any = None, page_snapshots: Any = None,
                               page_snapshots_truncated: bool = False, network_json: Any = None,
                               allowed_host: str | None = None, raw_download_vals: Any = None,
                               raw_evidence_quotes: Any = None, notes_out: list[str] | None = None,
                               control_states: Any = None,
                               json_matches_out: list[dict] | None = None,
                               allow_null_fields: bool = False, json_ld: Any = None,
                               pre_blocks: Any = None) -> str | None:
    """Validate structured records and require every scalar field value to be grounded in captured page data.

    Final-page text remains the baseline. Link titles/ARIA labels/alts/input values are exact-match evidence,
    relative URLs resolve against the page whose links are being checked, numeric fields compare as complete
    numeric tokens, untruncated snapshots cover earlier main-frame pages, and captured same-site JSON response
    scalars are evidence from the site's own data. A schema-declared boolean is accepted only with evidence
    of its actual value: a standalone true/false/yes/no token in the row's immediate text context, or an explicit
    checked/unchecked control state associated with that row. When notes_out is supplied, accepted values backed
    by evidence invisible in final page text get bounded verifier grounding notes.
    """
    if notes_out is not None:
        notes_out.clear()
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
    allowed_fields: list[str] = []
    strict_fields = False
    if schema:
        minimum, maximum, why = _schema_bounds(schema)
        if why:
            return why
        output_shape = normalized_output_schema(schema)
        if output_shape["error"]:
            return output_shape["error"]
        required_fields = output_shape["required"] or None
        allowed_fields = output_shape["allowed"]
        strict_fields = bool(output_shape["strict"])
    if minimum is not None and len(records) < minimum:
        return f"records contain {len(records)} items, fewer than schema min_items {minimum}"
    if maximum is not None and len(records) > maximum:
        return f"records contain {len(records)} items, more than schema max_items {maximum}"

    final_url = str(page_url or "")
    evidence_pages = _build_evidence_pages(page_text_folded, final_links, final_title_folded, final_url,
                                           attribute_values, attribute_details, page_snapshots,
                                           page_snapshots_truncated, allowed_host=allowed_host,
                                           pre_blocks=pre_blocks)
    downloads = {fold_text(value) for value in (download_vals or set()) if fold_text(value)}
    quotes = {fold_text(value) for value in (evidence_quotes or set()) if fold_text(value)}
    network_rows = (network_json_scalars(network_json, final_url)
                    + json_document_scalars(page_text_folded, final_url)
                    + json_ld_scalars(json_ld, final_url))
    field_types = schema_field_types(schema)
    array_fields = schema_field_array_types(schema)
    grounding_notes: list[str] = []
    # Memoize verified scalar strings across large tables (e.g. 1,800+ rows repeating 25 category/age tokens)
    # so repeated values do not re-run full-document regex scans thousands of times.
    scalar_ground_cache: dict[str, tuple[bool, str | None]] = {}

    def check_scalar(val_text: str, ctx: str, num: Any) -> tuple[bool, str | None]:
        want_note = (notes_out is not None and len(grounding_notes) < GROUNDING_NOTE_MAX_ITEMS)
        cached = scalar_ground_cache.get(val_text)
        if cached is not None and (not want_note or cached[1] is None or not cached[0]):
            return cached[0], None
        res_grounded, res_note = _value_grounding_in_pages(
            val_text, evidence_pages, downloads, quotes, ctx, network_rows, num,
            raw_downloads=raw_download_vals, raw_quotes=raw_evidence_quotes,
            json_matches_out=json_matches_out, need_note=want_note)
        if val_text not in scalar_ground_cache and json_matches_out is None:
            scalar_ground_cache[val_text] = (res_grounded, res_note)
        elif val_text not in scalar_ground_cache and not (res_note and "json_exact_match:" in res_note):
            scalar_ground_cache[val_text] = (res_grounded, res_note)
        return res_grounded, res_note

    # A declared list field may be [] on a record that legitimately has no items (no links, no obsoletes),
    # provided some record in the same extraction has items there; an all-empty field is still refused.
    nonempty_list_fields = {
        name
        for record in records if isinstance(record, dict)
        for name, value in record.items()
        if isinstance(value, list) and value
    }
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
            extra = sorted(keys - set(allowed_fields))
            if extra:
                return f"record {index} field {extra[0]!r} is not allowed by strict_fields"

        non_empty = 0
        first_empty = None
        for name, value in record.items():
            declared_type = field_types.get(name)
            if value is None and allow_null_fields:
                continue
            if isinstance(value, bool):
                if declared_type == "boolean":
                    if _boolean_value_grounded(value, record, name, evidence_pages, control_states):
                        non_empty += 1
                        continue
                    return (f"record {index} field {name!r} is a boolean without evidence of its "
                            "value associated with the row")
                return (f"record {index} field {name!r} must be a non-empty string or number, "
                        f"got {type(value).__name__}")
            if isinstance(value, list) and (declared_type in {"list", "array"} or name in array_fields):
                if (not value and name not in nonempty_list_fields) or len(value) > MAX_RECORDS:
                    return (f"record {index} field {name!r} list must contain 1..{MAX_RECORDS} non-empty scalar items, "
                            f"got {len(value)}")
                if not value:
                    continue
                for item_idx, item in enumerate(value):
                    if isinstance(item, bool) or not isinstance(item, (str, int, float)):
                        return (f"record {index} field {name!r}[{item_idx}] must be a non-empty string or number, "
                                f"got {type(item).__name__}")
                    item_text = item if isinstance(item, str) else str(item)
                    if not item_text.strip():
                        return f"record {index} field {name!r}[{item_idx}] is empty"
                    item_num = _parse_numeric_value(item_text)
                    item_ctx = f"record {index} field {name!r}[{item_idx}]"
                    grounded, note = check_scalar(item_text, item_ctx, item_num)
                    if not grounded:
                        return f"{item_ctx} value {item_text[:120]!r} is not grounded verbatim"
                    _append_grounding_note(grounding_notes, note)
                non_empty += 1
                continue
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
            token_value = boolean_token_value(text) if declared_type == "boolean" else None
            if token_value is not None:
                # A yes/no string for a boolean field is coerced to a bool: it must be bound to THIS field too.
                if _boolean_value_grounded(token_value, record, name, evidence_pages, control_states):
                    continue
                return (f"record {index} field {name!r} value {text[:120]!r} is not grounded: no evidence binds "
                        "it to the field's label, column or control")
            parsed_number = _parse_numeric_value(text)
            context = f"record {index} field {name!r}"
            grounded, note = check_scalar(text, context, parsed_number)
            if not grounded and "|" in text:
                pipe_parts = [p.strip() for p in text.split("|") if p.strip()]
                if len(pipe_parts) >= 2 and all(len(re.findall(r"\w", p)) >= 2 for p in pipe_parts):
                    part_ok = True
                    for part in pipe_parts:
                        p_ground, p_note = check_scalar(part, context, _parse_numeric_value(part))
                        if not p_ground:
                            part_ok = False
                            break
                        _append_grounding_note(grounding_notes, p_note)
                    if part_ok:
                        grounded = True
                        note = None
            if not grounded:
                return f"record {index} field {name!r} value {text[:120]!r} is not grounded verbatim"
            _append_grounding_note(grounding_notes, note)
        if non_empty == 0:
            if allow_null_fields and all(value is None for value in record.values()):
                return f"record {index} has no non-null scalar fields"
            return f"record {index} field {first_empty!r} is empty"
    if notes_out is not None:
        notes_out.extend(grounding_notes[:GROUNDING_NOTE_MAX_ITEMS])
    return None


def _answer_scalar_texts(answer: Any) -> list[str]:
    """Scalar answer values in traversal order, deduplicated by their exact JSON-ish text."""
    out: list[str] = []
    seen: set[str] = set()

    def add(value: Any) -> None:
        if isinstance(value, bool):
            text = "true" if value else "false"
        elif isinstance(value, int) and not isinstance(value, bool):
            text = str(value)
        elif isinstance(value, float) and math.isfinite(value):
            text = str(value)
        elif isinstance(value, str):
            text = value.strip()
        else:
            return
        if text and text not in seen:
            seen.add(text)
            out.append(text)

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for item in value.values():
                walk(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                walk(item)
        else:
            add(value)

    walk(answer)
    return out


def answer_page_evidence_excerpts(answer: Any, run: dict, allowed_host: str | None = None,
                                  limit: int = PAGE_EVIDENCE_EXCERPT_MAX_ITEMS) -> list[dict]:
    """Bounded excerpts from captured pages that ground final answer values.

    Only browser-captured final-page data and same-host page snapshots are scanned. Network JSON, downloads,
    runtime evidence quotes and the model-authored answer itself are never evidence sources here; without a
    same-host page match a value simply contributes no excerpt.
    """
    if not isinstance(run, dict) or answer in (None, "", []):
        return []
    final_url = str(run.get("final_url") or "")
    page_text = str(run.get("final_text") or "")[:FINAL_TEXT_EXPORT_CHARS]
    pages = _build_evidence_pages(page_text, run.get("final_links"), run.get("final_title") or "", final_url,
                                  run.get("final_attributes"), run.get("final_attribute_details"),
                                  run.get("page_snapshots"), bool(run.get("page_snapshots_truncated")),
                                  allowed_host=allowed_host)
    rows: list[dict] = []

    final_key_now = final_url.split("#", 1)[0].rstrip("/")
    visible_folded = fold_text(str(run.get("final_text") or "")[:FINAL_TEXT_EXPORT_CHARS])

    def exportable_row(row: dict) -> bool:
        """Earlier-page rows always export; final-page rows export only evidence invisible in final_text."""
        url = row.get("url") or ""
        excerpt = str(row.get("excerpt") or "")
        if not url or not excerpt:
            return False
        if url.split("#", 1)[0].rstrip("/") == final_key_now:
            return (row.get("source") in {"attribute", "link", "title"}
                    and fold_text(excerpt) not in visible_folded)
        return _snapshot_url_allowed(url, final_url, allowed_host)

    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    seen_values: set[str] = set()
    processed = 0
    for value in _answer_scalar_texts(answer):
        if value in seen_values:
            continue
        seen_values.add(value)
        parsed = _parse_numeric_value(value)
        _value_grounding_in_pages(value, pages, set(), set(), "receipt evidence", network_rows=[],
                                  parsed_number=parsed if parsed is not None else _PARSE_UNSET,
                                  raw_downloads=[], raw_quotes=[], matches_out=rows, need_note=False)
        for row in rows[processed:]:
            url = row.get("url") or ""
            excerpt = str(row.get("excerpt") or "")
            # Visible final-page text is already exported as final_text/page_excerpt. Attribute/link/title evidence
            # is not, so it gets its own bounded same-host observed-attribute row when truncation hid it.
            if not exportable_row(row):
                continue
            key = (url, excerpt)
            if key in seen:
                continue
            seen.add(key)
            out.append({"url": url, "excerpt": excerpt, "source": row.get("source") or "page"})
            if len(out) >= limit:
                return out
        processed = len(rows)
    return out


def answer_pre_block_evidence_excerpts(answer: Any, run: dict, allowed_host: str | None = None,
                                       limit: int = PAGE_EVIDENCE_EXCERPT_MAX_ITEMS) -> list[dict]:
    """Bounded exact fixed-width lines captured by ``read_pre_lines`` that contain answer scalars.

    Unlike folded text excerpts these rows keep leading and trailing spaces byte-for-byte; the runtime captured
    the complete DOM ``textContent`` before the script could edit it.  They are evidence samples, not the answer.
    """
    if not isinstance(run, dict) or answer in (None, "", []):
        return []
    final_url = str(run.get("final_url") or "")
    base_url = final_url
    if not base_url and allowed_host:
        host_text = str(allowed_host)
        base_url = host_text if host_text.startswith(("http://", "https://")) else "https://" + host_text
    blocks = run.get("pre_blocks")
    if not isinstance(blocks, (list, tuple)):
        return []
    values = list(dict.fromkeys(_answer_scalar_texts(answer)))[:300]
    if not values:
        return []
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for block in blocks[:20]:
        if not isinstance(block, dict):
            continue
        url = str(block.get("url") or "")
        text = block.get("text")
        if not url or not isinstance(text, str) or not text:
            continue
        if base_url and not _same_site_url(url, base_url):
            continue
        lines = text.split("\n")
        folded_lines = [fold_text(line) for line in lines]
        for value in values:
            needle = fold_text(value)
            if len(needle) < 3:
                continue
            index = next((i for i, line in enumerate(folded_lines) if needle in line), None)
            if index is None:
                continue
            excerpt = lines[index]
            if len(excerpt) > 1000:
                continue
            key = (url, excerpt)
            if key in seen:
                continue
            seen.add(key)
            row = {"url": url, "excerpt": excerpt, "source": "pre_block"}
            if block.get("selector"):
                row["selector"] = str(block.get("selector") or "")[:240]
            out.append(row)
            if len(out) >= limit:
                return out
    return out


_ZERO_RESULTS_CLASSIC_RE = re.compile(
    r"(?:\b0\s+(?:results?|records?|items?|matches?|entries)\b"
    r"|\bno\s+(?:matching\s+)?(?:results?|records?|items?|matches?|entries)\b"
    r"|\bnothing\s+(?:found|matched)\b|\b0\s+found\b)",
    re.I,
)
_ZERO_RESULTS_404_RE = re.compile(
    r"(?:\b(?:this\s+|the\s+)?page\s+(?:you\s+(?:requested|are\s+looking\s+for)\s+)?"
    r"(?:(?:was|is)\s+not\s+found|not\s+found|(?:could\s+not|cannot|can't)\s+be\s+found)\b"
    r"|\b404\b(?:\s*[-:|/\u2014\u2013]\s*|\s+)(?:error\s*[-:|/\u2014\u2013]?\s*)?(?:page\s+)?not\s+found\b"
    r"|\berror\s+404\b[^\n]{0,40}\bnot\s+found\b"
    r"|\bnot\s+found\s*\(\s*404\s*\))",
    re.I,
)
_NOT_FOUND_CONDITIONAL_RE = re.compile(
    r"(?:\b(?:if|when|unless|whether|otherwise|returns?|raises?|throws?|default(?:s)?|fallback|check(?:s|ing)?)\b"
    r"|\b(?:have|has|had|did)\s+not\s+found\b)",
    re.I,
)
_NOT_FOUND_GENERIC_TOKENS = frozenset({
    "not", "found", "was", "were", "is", "are", "be", "could", "cannot", "can", "t",
    "error", "status", "http", "code", "message", "the", "a", "an", "this", "that", "it",
    "sorry", "oops", "unable", "to", "requested", "here", "there", "in", "on", "at", "for", "of",
})
_ZERO_RESULTS_RE = re.compile(
    r"(?:\b0\s+(?:results?|records?|items?|matches?|entries)\b"
    r"|\bno\s+(?:matching\s+)?(?:results?|records?|items?|matches?|entries)\b"
    r"|\bnothing\s+(?:found|matched)\b|\b0\s+found\b"
    r"|\b(?:this\s+|the\s+)?page\s+(?:you\s+(?:requested|are\s+looking\s+for)\s+)?"
    r"(?:(?:was|is)\s+not\s+found|not\s+found|(?:could\s+not|cannot|can't)\s+be\s+found)\b"
    r"|\b404\b(?:\s*[-:|/\u2014\u2013]\s*|\s+)(?:error\s*[-:|/\u2014\u2013]?\s*)?(?:page\s+)?not\s+found\b"
    r"|\berror\s+404\b[^\n]{0,40}\bnot\s+found\b"
    r"|\bnot\s+found\s*\(\s*404\s*\)"
    r"|\b(?:could\s+not|cannot|can't)\s+be\s+found\b"
    r"|\bnot\s+found\b)",
    re.I,
)


def schema_allows_empty_records(schema: dict | None) -> bool:
    """Whether an array/records schema explicitly or implicitly permits zero rows."""
    if not isinstance(schema, dict) or not schema:
        return False
    declared = str(schema.get("type") or "").strip().casefold()
    array_schema = declared == "array" or "items" in schema or "min_items" in schema or "max_items" in schema
    if not array_schema:
        return False
    minimum = schema.get("min_items")
    return minimum is None or minimum == 0


def _zero_results_line(line: str) -> bool:
    line = " ".join(str(line or "").split())
    if not line or not _ZERO_RESULTS_RE.search(line):
        return False
    folded = line.casefold()
    if any(x in folded for x in ("cart", "basket", "stock", "left", "available", "sold", "wishlist", "related")):
        return False
    if _ZERO_RESULTS_CLASSIC_RE.search(line):
        if re.search(r"\b(?:0\s+items?|no\s+items?)\b", folded) and not re.search(
                r"\b(?:results?|search|listing|products?|records?|matches?)\b", folded):
            return False
        return True
    if _NOT_FOUND_CONDITIONAL_RE.search(folded):
        return False
    if _ZERO_RESULTS_404_RE.search(line):
        return True
    if len(line) > 200:
        return False
    # Target-bound "not found" / "could not be found" requires a non-generic subject/target token on the line.
    tokens = re.findall(r"[a-z0-9]+", folded)
    return any(tok not in _NOT_FOUND_GENERIC_TOKENS and len(tok) >= 2 for tok in tokens)


def zero_results_evidence(page_text: Any, results_text: Any = None) -> bool:
    """Visible absence evidence bound to the requested results region.

    When the browser isolated a main results container, only that container counts: a "no results" empty state in
    a related/recommendation panel never proves the requested result set is empty. Without a captured region the
    line check remains the fallback for callers that have no DOM structure at all.
    """
    region = str(results_text or "")
    if region.strip():
        head = " ".join(region.split())[:160].casefold()
        if any(x in head for x in ("related", "recommend", "recently viewed", "you may also", "sidebar")):
            return False
        return any(_zero_results_line(line) for line in region.splitlines()) or bool(_zero_results_line(region))
    if results_text is not None:
        return False
    return any(_zero_results_line(line) for line in str(page_text or "").splitlines())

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


def _canonical_navigation_url(value: Any) -> str:
    """A real http(s) URL without its fragment, or empty for non-navigation values."""
    if not isinstance(value, str) or not value.strip():
        return ""
    try:
        url = urlunsplit(urlsplit(urldefrag(value.strip())[0])._replace(fragment=""))
        parts = urlsplit(url)
    except ValueError:
        return ""
    return url if parts.scheme in ("http", "https") and parts.netloc else ""


def _flatten_url_values(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        out: list[str] = []
        for item in value:
            out.extend(_flatten_url_values(item))
        return out
    if isinstance(value, (set, frozenset)):
        out: list[str] = []
        for item in sorted(value, key=str):
            out.extend(_flatten_url_values(item))
        return out
    return []


def _flatten_scope_values(value: Any) -> list[Any]:
    """Flatten host collections while preserving (host, port) origin pairs as one entry."""
    if isinstance(value, str):
        return [value]
    if (isinstance(value, (list, tuple)) and len(value) == 2 and isinstance(value[0], str)
            and (value[1] is None or isinstance(value[1], int) or str(value[1]).isdigit())):
        return [value]
    if isinstance(value, (list, tuple)):
        out: list[Any] = []
        for item in value:
            out.extend(_flatten_scope_values(item))
        return out
    if isinstance(value, (set, frozenset)):
        out: list[Any] = []
        for item in sorted(value, key=str):
            out.extend(_flatten_scope_values(item))
        return out
    return []


def _url_target_host_port(url: str, *, strip_www: bool = True) -> tuple[str, int] | None:
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower().rstrip(".")
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not host:
        return None
    if port is None:
        port = 443 if parts.scheme == "https" else 80
    if strip_www and host.startswith("www."):
        host = host[4:]
    return host, port


def _scope_host_port(value: Any, *, strip_www: bool = True) -> tuple[str, int | None] | None:
    """Canonical host scope entry; a bare host has no port restriction, matching the egress proxy."""
    if isinstance(value, (list, tuple)) and len(value) == 2 and isinstance(value[0], str):
        base = _scope_host_port(value[0], strip_www=strip_www)
        if base is None:
            return None
        try:
            pair_port = None if value[1] in (None, "") else int(value[1])
        except (TypeError, ValueError):
            return None
        if pair_port is not None and not (0 < pair_port < 65536):
            return None
        return base[0], pair_port
    if not isinstance(value, str):
        return None
    text = value.strip()
    wildcard = text.startswith("*.")
    if wildcard:
        text = text[2:]
    explicit_scheme = "://" in text
    try:
        parts = urlsplit(text if explicit_scheme else "//" + text)
        host = (parts.hostname or "").lower().rstrip(".")
        port = parts.port
    except ValueError:
        return None
    if not host:
        return None
    if strip_www and host.startswith("www."):
        host = host[4:]
    if explicit_scheme and port is None:
        port = 443 if parts.scheme == "https" else 80 if parts.scheme == "http" else None
    if wildcard:
        host = "*." + host
    return host, port


def _navigation_host_in_scope(url: str, scope_values: list[Any], *, exact_hosts: bool = False) -> bool:
    """Host-scope check for reconstructed navigation provenance.

    Explicit operator envelopes are exact, matching runtime/siteprobe. The legacy www./apex twin alias applies
    only when scope was derived from the task site/start URL rather than explicitly granted.
    """
    strip_www = not exact_hosts
    target = _url_target_host_port(url, strip_www=strip_www)
    if target is None:
        return False
    host, port = target
    for value in scope_values:
        scope = _scope_host_port(value, strip_www=strip_www)
        if scope is None:
            continue
        pattern, scope_port = scope
        if scope_port is not None and int(scope_port) != port:
            continue
        if pattern.startswith("*."):
            if host.endswith("." + pattern[2:]):
                return True
        elif host == pattern:
            return True
    return False


def _scoped_navigation_hosts(spec: StepSpec | dict, step: StepSpec, out: dict, view: dict,
                             site: str | None) -> tuple[dict[str, Any], bool]:
    """Operator/task host scope for navigation provenance; never task prose.

    An explicit operator envelope is the strict upper bound. Task/runtime ``allowed_hosts`` can narrow it,
    never widen it: when both are present a reconstructed host must match both sides. ``explicit`` means
    matching must stay exact and must not widen example.com to www.example.com.
    """
    operator_groups: list[list[Any]] = []
    allowed_values: list[Any] = []
    operator_present = False
    allowed_present = False

    def collect(container: Any, *, step_attributes: bool = False) -> None:
        nonlocal operator_present, allowed_present
        if step_attributes:
            pairs = (("operator_allowed_hosts", getattr(container, "operator_allowed_hosts", None)),
                     ("allowed_hosts", getattr(container, "allowed_hosts", None)))
        elif isinstance(container, dict):
            pairs = (("operator_allowed_hosts", container.get("operator_allowed_hosts")),
                     ("allowed_hosts", container.get("allowed_hosts")))
        else:
            return
        for key, value in pairs:
            if value is None:
                continue
            if key == "operator_allowed_hosts":
                operator_present = True
                operator_groups.append(_flatten_scope_values(value))
            else:
                allowed_present = True
                allowed_values.extend(_flatten_scope_values(value))

    collect(step, step_attributes=True)
    containers = [spec if isinstance(spec, dict) else None, out, view,
                  out.get("last_run") if isinstance(out.get("last_run"), dict) else None]
    for container in containers:
        collect(container)

    if operator_present or allowed_present:
        return {"operator_groups": operator_groups, "operator_present": operator_present,
                "allowed": allowed_values, "allowed_present": allowed_present}, True
    values: list[Any] = []
    for value in (site, step.site, step.start_url, out.get("start_url"), view.get("start_url")):
        if value and value not in values:
            values.append(value)
    if values:
        return {"operator": [], "operator_present": False, "allowed": values, "allowed_present": True}, False
    final_values = [view.get("final_url")] if view.get("final_url") else []
    return {"operator": [], "operator_present": False, "allowed": final_values, "allowed_present": True}, False


_REDIRECT_DOCUMENT_STATUSES = {301, 302, 303, 307, 308}
_REDIRECT_CHAIN_LIMIT = 32


def _document_response_status(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _navigation_chain_url(value: Any) -> str:
    if isinstance(value, str):
        return _canonical_navigation_url(value)
    if isinstance(value, dict):
        for key in ("url", "to", "final_url"):
            url = _canonical_navigation_url(value.get(key))
            if url:
                return url
    return ""


def _navigation_chain_urls(value: Any) -> list[str]:
    if isinstance(value, str):
        url = _canonical_navigation_url(value)
        return [url] if url else []
    if not isinstance(value, (list, tuple)):
        return []
    urls: list[str] = []
    for item in value:
        url = _navigation_chain_url(item)
        if url and (not urls or urls[-1] != url):
            urls.append(url)
    return urls


def _last_navigation_chain_url(value: Any) -> str:
    urls = _navigation_chain_urls(value)
    return urls[-1] if urls else ""


def _header_value(headers: Any, wanted: str) -> str:
    if isinstance(headers, dict):
        items = list(headers.items())
    elif isinstance(headers, (list, tuple)):
        items = []
        for entry in headers:
            if isinstance(entry, dict):
                items.append((entry.get("name"), entry.get("value")))
            elif isinstance(entry, (list, tuple)) and len(entry) >= 2:
                items.append((entry[0], entry[1]))
    else:
        return ""
    wanted = wanted.casefold()
    for name, value in items:
        if str(name).casefold() == wanted:
            return str(value or "")
    return ""


def _explicit_redirect_target(row: Any, url: str) -> str:
    if not isinstance(row, dict):
        return ""
    target = row.get("redirect_to") or row.get("location")
    if not target:
        target = _header_value(row.get("headers"), "location")
    if not isinstance(target, str) or not target.strip():
        return ""
    return _canonical_navigation_url(urljoin(url, target.strip()))


def _redirect_linkage_fields(row: Any, url: str) -> dict:
    fields = {}
    if not isinstance(row, dict):
        return fields
    for key in ("redirect_chain", "redirected_from_chain", "redirects"):
        chain = _navigation_chain_urls(row.get(key))
        if chain:
            fields["redirect_chain"] = chain
            break
    for key in ("redirect_from", "redirected_from"):
        parent = _last_navigation_chain_url(row.get(key))
        if parent:
            fields["redirect_from"] = parent
            break
    target = _explicit_redirect_target(row, url)
    if target:
        fields["redirect_to"] = target
    return fields


def _document_response_row(row: Any) -> dict | None:
    """A top-level document response row, or None for subresources/downloads/malformed rows."""
    if not isinstance(row, dict):
        return None
    url = _canonical_navigation_url(row.get("url"))
    if not url:
        return None
    resource_type = str(row.get("resource_type") or row.get("type") or "").strip().casefold()
    if resource_type and resource_type != "document":
        return None
    for key in ("navigation", "main_frame", "is_navigation", "nav"):
        if row.get(key) is False:
            return None
    if (row.get("attachment") or row.get("download") or row.get("is_download")
            or row.get("aborted") or row.get("failed") or row.get("error")):
        return None
    headers = row.get("headers")
    if "attachment" in _header_value(headers, "content-disposition").casefold():
        return None
    result = {"url": url, "status": _document_response_status(row.get("status"))}
    result.update(_redirect_linkage_fields(row, url))
    return result


def _document_response_rows(container: Any) -> list[dict]:
    if not isinstance(container, dict):
        return []
    rows: list[dict] = []
    raw_rows = container.get("document_responses")
    for raw in raw_rows if isinstance(raw_rows, (list, tuple)) else ():
        row = _document_response_row(raw)
        if row is not None:
            rows.append(row)
    final_row = _document_response_row(container.get("final_document_response"))
    if final_row is not None and (not rows or rows[-1] != final_row):
        rows.append(final_row)
    return rows


def _accepted_navigation_containers(out: dict) -> list[dict]:
    """The accepted solve run only: last_run plus legacy top-level run fields, never prior attempts."""
    containers: list[dict] = []
    last_run = out.get("last_run")
    if isinstance(last_run, dict):
        containers.append(last_run)
    containers.append(out)
    return containers


def _committed_navigation_urls(containers: list[dict], existing_values: Any, final_url: Any) -> list[str]:
    """Frame-commit proof carried by rt's visited_urls/framenavigated capture and final page.url."""
    urls: list[str] = []

    def add(value: Any) -> None:
        url = _canonical_navigation_url(value)
        if url and url not in urls:
            urls.append(url)

    for value in _flatten_url_values(existing_values):
        add(value)
    for container in containers:
        add(container.get("final_url"))
    add(final_url)
    return urls


def _append_unique_chain(chains: list[list[str]], chain: list[str]) -> None:
    if chain and chain not in chains:
        chains.append(chain)


def _normalised_committed_chain(chain_values: Any, landing_url: Any, committed_urls: set[str], host_allowed) -> list[str]:
    """Canonical ordered chain, accepted only when its explicit landing URL committed in scope."""
    landing = _canonical_navigation_url(landing_url)
    if not landing or landing not in committed_urls or not host_allowed(landing):
        return []
    urls = _navigation_chain_urls(chain_values)
    if not urls:
        return []
    if urls[-1] != landing:
        if landing in urls:
            return []
        urls.append(landing)
    return urls if len(urls) > 1 else []


def _committed_document_status(status: int) -> bool:
    """Whether a document response status can represent a committing navigation."""
    return 200 <= status < 300 and status not in {204, 205}


def _terminal_row_committed(row: dict, committed_urls: set[str], host_allowed) -> bool:
    """Whether THIS response row is both commit-shaped and backed by frame-commit evidence."""
    url = row.get("url") or ""
    return bool(url and url in committed_urls and host_allowed(url)
                and _committed_document_status(row.get("status") or 0))


def _nearest_previous_row_index(rows: list[dict], url: str, before: int) -> int:
    for index in range(before - 1, -1, -1):
        if rows[index].get("url") == url:
            return index
    return -1


def _chain_leading_to_row(rows: list[dict], terminal_index: int) -> list[str]:
    """Explicit redirect predecessors for one terminal row, resolved backwards in capture order.

    A redirect row is linked only to the next response for its target URL. If an earlier response for that
    same target intervenes (for example a non-committing 204), the redirect is never reused for a later
    same-URL navigation.
    """
    terminal = rows[terminal_index]
    terminal_url = terminal.get("url") or ""
    if not terminal_url:
        return []
    chain = [terminal_url]
    seen = {terminal_url}
    current_index = terminal_index
    current_url = terminal_url
    while len(chain) < _REDIRECT_CHAIN_LIMIT:
        row = rows[current_index]
        parent = row.get("redirect_from") or ""
        if parent == current_url:
            parent = ""
        parent_index = -1
        if parent:
            parent_index = _nearest_previous_row_index(rows, parent, current_index)
        else:
            for index in range(current_index - 1, -1, -1):
                candidate = rows[index]
                if candidate.get("url") == current_url:
                    break
                if (candidate.get("status") in _REDIRECT_DOCUMENT_STATUSES
                        and candidate.get("redirect_to") == current_url):
                    parent = candidate.get("url") or ""
                    parent_index = index
                    break
        if not parent or parent in seen:
            break
        chain.append(parent)
        seen.add(parent)
        if parent_index < 0:
            break
        current_index = parent_index
        current_url = parent
    chain.reverse()
    return chain if len(chain) > 1 else []


def _explicit_chains_from_rows(rows: list[dict], committed_urls: set[str], host_allowed) -> list[list[str]]:
    """Ordered redirect chains whose own terminal response committed, never response-array adjacency."""
    chains: list[list[str]] = []
    for index, row in enumerate(rows):
        if not _terminal_row_committed(row, committed_urls, host_allowed):
            continue
        chain = _normalised_committed_chain(row.get("redirect_chain") or (), row["url"], committed_urls, host_allowed)
        _append_unique_chain(chains, chain)
        chain = _chain_leading_to_row(rows, index)
        chain = _normalised_committed_chain(chain, row["url"], committed_urls, host_allowed)
        _append_unique_chain(chains, chain)
    return chains


def _structured_redirect_rows(value: Any) -> list[dict]:
    rows: list[dict] = []
    for item in value if isinstance(value, (list, tuple)) else ():
        if not isinstance(item, dict):
            continue
        url = _canonical_navigation_url(item.get("url") or item.get("from") or item.get("source"))
        if not url:
            continue
        row = {"url": url, "status": _document_response_status(item.get("status"))}
        row.update(_redirect_linkage_fields(item, url))
        rows.append(row)
    return rows


def _explicit_redirect_chain_value_chains(value: Any, committed_urls: set[str], host_allowed) -> list[list[str]]:
    chains: list[list[str]] = []
    for chain in _explicit_chains_from_rows(_structured_redirect_rows(value), committed_urls, host_allowed):
        _append_unique_chain(chains, chain)
    return chains


def _navigation_request_rows(raw_rows: Any) -> list[dict]:
    rows: list[dict] = []
    for req in raw_rows if isinstance(raw_rows, (list, tuple)) else ():
        if isinstance(req, dict):
            navigation = bool(req.get("navigation") or req.get("main_frame") or req.get("is_navigation") or req.get("nav"))
            url = _canonical_navigation_url(req.get("url"))
            status = _document_response_status(req.get("status"))
        elif isinstance(req, (list, tuple)) and len(req) >= 2:
            navigation = bool(req[2]) if len(req) >= 3 else False
            url = _canonical_navigation_url(req[1])
            status = _document_response_status(req[5]) if len(req) >= 6 else 0
        else:
            continue
        if not navigation or not url:
            continue
        row = {"url": url, "status": status}
        if isinstance(req, dict):
            row.update(_redirect_linkage_fields(req, url))
        rows.append(row)
    return rows


def _response_backed_redirect_chains(container: dict, committed_urls: list[str], host_allowed) -> list[list[str]]:
    """Explicitly linked redirect chains whose landing URLs have frame-commit proof.

    Array adjacency is deliberately insufficient evidence: an unrelated redirect followed by a separate
    navigation must not become part of the visit. Structured redirect chains, redirected_from parentage and
    redirect_to/location links are the only accepted provenance.
    """
    committed = set(committed_urls)
    chains: list[list[str]] = []
    for chain in _explicit_chains_from_rows(_document_response_rows(container), committed, host_allowed):
        _append_unique_chain(chains, chain)
    for chain in _explicit_redirect_chain_value_chains(container.get("redirect_chain"), committed, host_allowed):
        _append_unique_chain(chains, chain)
    request_rows = _navigation_request_rows(container.get("requests"))
    for chain in _explicit_chains_from_rows(request_rows, committed, host_allowed):
        _append_unique_chain(chains, chain)
    return chains


def _observed_navigation_urls(out: dict, existing_values: Any, final_url: Any,
                              scope_values: dict[str, Any], exact_hosts: bool) -> list[list[str]]:
    """Accepted-run explicitly linked redirect chains, excluding every prior attempt."""
    containers = _accepted_navigation_containers(out)
    committed = _committed_navigation_urls(containers, existing_values, final_url)

    def host_allowed(url: str) -> bool:
        if scope_values.get("operator_present"):
            groups = scope_values.get("operator_groups")
            if groups is None:
                groups = [scope_values.get("operator") or []]
            if not groups or any(not _navigation_host_in_scope(url, group, exact_hosts=exact_hosts) for group in groups):
                return False
            if scope_values.get("allowed_present"):
                return _navigation_host_in_scope(url, scope_values.get("allowed") or [], exact_hosts=exact_hosts)
            return True
        return _navigation_host_in_scope(url, scope_values.get("allowed") or [], exact_hosts=exact_hosts)

    chains: list[list[str]] = []
    for container in containers:
        for chain in _response_backed_redirect_chains(container, committed, host_allowed):
            scoped: list[str] = []
            for url in chain:
                if host_allowed(url) and url not in scoped:
                    scoped.append(url)
            if len(scoped) > 1:
                _append_unique_chain(chains, scoped)
    return chains


def _cap_navigation_urls(urls: list[str], final_url: Any, limit: int = 50) -> list[str]:
    if len(urls) <= limit:
        return urls
    final = _canonical_navigation_url(final_url)
    if final and final in urls:
        if urls.index(final) < limit:
            return urls[:limit]
        return urls[:limit - 1] + [final]
    return urls[:limit]


def _merge_navigation_provenance_urls(existing_values: Any, candidate_values: Any, final_url: Any,
                                      limit: int | None = 50) -> list[str]:
    """Merge committed frame URLs with explicit chains, predecessors immediately before their landing."""
    final = _canonical_navigation_url(final_url)
    chain_rows: list[list[str]] = []
    for chain in candidate_values or ():
        urls = _navigation_chain_urls(chain)
        if len(urls) > 1:
            chain_rows.append(urls)

    predecessor_urls = {url for chain in chain_rows for url in chain[:-1]}
    landing_urls = {chain[-1] for chain in chain_rows}
    removable_predecessors = predecessor_urls - landing_urls
    base: list[str] = []
    for value in _flatten_url_values(existing_values):
        url = _canonical_navigation_url(value)
        if url and url not in base and url not in removable_predecessors:
            base.append(url)

    by_landing: dict[str, list[str]] = {}
    for chain in chain_rows:
        landing = chain[-1]
        predecessors = by_landing.setdefault(landing, [])
        for url in chain[:-1]:
            if url != landing and url not in predecessors:
                predecessors.append(url)

    merged: list[str] = []
    seen: set[str] = set()

    def emit(url: str) -> None:
        if url and url not in seen:
            seen.add(url)
            merged.append(url)

    def emit_predecessors(landing: str) -> None:
        for url in by_landing.get(landing, ()):
            emit(url)

    for url in base:
        emit_predecessors(url)
        emit(url)
    for chain in chain_rows:
        landing = chain[-1]
        if landing in seen:
            continue
        for url in chain[:-1]:
            emit(url)
        emit(landing)
    if final:
        if final not in seen:
            emit_predecessors(final)
        emit(final)
    if limit is None:
        return merged
    return _cap_navigation_urls(merged, final, limit)


FINAL_TEXT_EXPORT_CHARS = 48000
PAGE_EXCERPT_ANSWER_WINDOW_CHARS = 180
MAX_CLASSIFIED_PROVENANCE_VALUES = 512
MAX_MISSING_PROVENANCE_SEARCHES = 128
MAX_MISSING_PROVENANCE_SCAN_CHARS = 8_000_000


def _stratified_provenance_values(values: list[str], limit: int) -> list[str]:
    """Bounded head/middle/tail sample, preserving source order inside each stratum."""
    if len(values) <= limit:
        return list(values)
    if limit <= 0:
        return []
    base_count, remainder = divmod(limit, 3)
    counts = [base_count + (1 if remainder else 0),
              base_count + (1 if remainder > 1 else 0),
              base_count]
    count = len(values)
    spans = [
        (0, counts[0]),
        (max(0, (count - counts[1]) // 2), min(count, max(0, (count - counts[1]) // 2) + counts[1])),
        (max(0, count - counts[2]), count),
    ]
    out: list[str] = []
    seen: set[str] = set()
    for start, end in spans:
        for value in values[start:end]:
            if value not in seen:
                seen.add(value)
                out.append(value)
    for value in values:
        if len(out) >= limit:
            break
        if value not in seen:
            seen.add(value)
            out.append(value)
    return out[:limit]


def _folded_literal_pattern(value: Any) -> str:
    tokens = [part for part in re.split(r"\s+", str(value or "").strip()) if part]
    return r"\s+".join(re.escape(part) for part in tokens)


def _folded_answer_rx(value: Any):
    pattern = _folded_literal_pattern(value)
    return re.compile(pattern, re.I) if pattern else None


_ISO_DATE_VALUE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_VERSION_FRAGMENT_RE = re.compile(r"\d+(?:\.\d+)+")
_MONTH_NAMES = (
    ("Jan", "January"), ("Feb", "February"), ("Mar", "March"), ("Apr", "April"),
    ("May", "May"), ("Jun", "June"), ("Jul", "July"), ("Aug", "August"),
    ("Sep", "September"), ("Oct", "October"), ("Nov", "November"), ("Dec", "December"),
)


def _date_boundary_pattern(term: str) -> str:
    # Human changelog dates must not match inside another date (`19 Mar 2003` for `9 Mar 2003`).
    return rf"(?<![A-Za-z0-9]){_folded_literal_pattern(term)}(?![A-Za-z0-9])"


def _answer_provenance_rx(value: Any):
    """Case/folded whitespace matcher plus verbatim renderings of ISO dates and embedded versions."""
    base_pattern = _folded_literal_pattern(value)
    if not base_pattern:
        return None
    patterns = [base_pattern]
    text = str(value or "").strip()
    iso = _ISO_DATE_VALUE_RE.fullmatch(text)
    if iso is not None:
        year, month, day = int(iso.group(1)), int(iso.group(2)), int(iso.group(3))
        if 1 <= month <= 12 and 1 <= day <= 31:
            abbrev, full = _MONTH_NAMES[month - 1]
            for month_name in (abbrev, full):
                for day_text in (str(day), f"{day:02d}"):
                    pattern = _date_boundary_pattern(f"{day_text} {month_name} {year}")
                    if pattern not in patterns:
                        patterns.append(pattern)
    # Compound answers such as `1.2.0_to_1.2.5` identify changelog rows by each embedded release token.
    for match in _VERSION_FRAGMENT_RE.finditer(text):
        token = match.group(0)
        if token == text:
            continue
        before = text[match.start() - 1] if match.start() else ""
        after = text[match.end()] if match.end() < len(text) else ""
        # Compound identifiers (`1.2.0_to_1.2.5`, `version_1.2.0`) expose release tokens; dense filenames
        # such as `perl-5.28.0.tar.gz` do not, and treating their embedded version as a synonym is both noisy
        # and prohibitively expensive on archive tables.
        if (before and (before.isalnum() or before in ".-")) or (after and (after.isalnum() or after in ".-")):
            continue
        pattern = rf"(?<!\d){re.escape(token)}(?![\d.])"
        if pattern not in patterns:
            patterns.append(pattern)
    if len(patterns) == 1:
        return re.compile(patterns[0], re.I)
    return re.compile("(?:" + "|".join(patterns) + ")", re.I)


def _folded_answer_in_text(text: Any, value: Any) -> bool:
    rx = _folded_answer_rx(value)
    return bool(rx is not None and rx.search(str(text or "")))


def _verbatim_answer_window(text: Any, value: Any, radius: int = PAGE_EXCERPT_ANSWER_WINDOW_CHARS) -> str:
    """Compact verbatim line/window around one folded answer match in *text*, or empty when absent."""
    source = str(text or "")
    rx = _folded_answer_rx(value)
    if not source or rx is None:
        return ""
    match = rx.search(source)
    if match is None:
        return ""
    start, end = match.span()
    line_start = source.rfind("\n", 0, start) + 1
    line_end = source.find("\n", end)
    if line_end < 0:
        line_end = len(source)
    # A table row/prose line is the most useful provenance unit, but a minified or very long line is bounded to
    # the requested ±radius character window around the verbatim hit.
    if 0 < line_end - line_start <= (end - start) + (2 * radius):
        snippet = source[line_start:line_end]
    else:
        snippet = source[max(0, start - radius):min(len(source), end + radius)]
    return snippet.strip(" \t\r\n")


def _final_text_with_answer_provenance(answer: Any, final_text: Any, full_text: Any,
                                       budget: int = FINAL_TEXT_EXPORT_CHARS,
                                       deferred_out: list[dict] | None = None) -> str | None:
    """Bounded receipt page text whose tail carries verbatim windows for answers outside the head slice.

    The export is byte-for-byte the existing head slice whenever every scalar answer value is already visible
    there. Only missing values are searched, case-insensitively with whitespace folded, first in the full final
    page capture and then in the long-page full_text snippets.
    """
    if not isinstance(final_text, str):
        return None
    base = final_text[:budget]
    if len(final_text) <= budget and not str(full_text or ""):
        return base  # short pages keep the existing export untouched and do no provenance search
    values = list(dict.fromkeys(_answer_scalar_texts(answer)))
    if not values:
        return base

    separator = "\n...\n[... page text omitted ...]\n"
    full_source = str(full_text or "")
    stable_source_ids = {id(base), id(final_text), id(full_source)}
    scan_cache: dict[int, tuple[str, str | None]] = {}
    casefold_cache: dict[int, tuple[str, str]] = {}
    matcher_cache: dict[str, dict[str, Any]] = {}

    def _casefolded(text: str) -> str:
        if id(text) not in stable_source_ids:
            return text.casefold()
        key = id(text)
        row = casefold_cache.get(key)
        if row is None or row[0] is not text:
            row = (text, text.casefold())
            casefold_cache[key] = row
        return row[1]

    def _literal_tokens_missing(text: str, row: dict[str, Any]) -> bool:
        """Cheap negative exact-literal prefilter; positive matches still use the regex span."""
        folded = _casefolded(text)
        tokens = sorted(row["casefold_tokens"], key=len, reverse=True)
        return any(token and token not in folded for token in tokens[:2])

    def _ascii_folded(text: str) -> str | None:
        if not text.isascii():
            return None
        if id(text) not in stable_source_ids:
            return text.lower()
        key = id(text)
        row = scan_cache.get(key)
        if row is None or row[0] is not text:
            row = (text, text.lower())
            scan_cache[key] = row
        return row[1]

    def _get_matcher(val: str) -> dict[str, Any]:
        row = matcher_cache.get(val)
        if row is None:
            simple = val.lower() if val.isascii() and not any(ch.isspace() for ch in val) else None
            synonyms = _ISO_DATE_VALUE_RE.fullmatch(val) is not None
            if not synonyms:
                for match in _VERSION_FRAGMENT_RE.finditer(val):
                    if match.group(0) == val:
                        continue
                    before = val[match.start() - 1] if match.start() else ""
                    after = val[match.end()] if match.end() < len(val) else ""
                    if not ((before and (before.isalnum() or before in ".-")) or (after and (after.isalnum() or after in ".-"))):
                        synonyms = True
                        break
            semantic = simple is None or synonyms
            ascii_tokens = [part.lower() for part in val.split()] if val.isascii() else []
            casefold_tokens = [part.casefold() for part in val.split()]
            row = {"simple": simple, "semantic": semantic, "synonyms": synonyms, "rx": None, "compiled": False,
                   "exact_rx": None, "exact_compiled": False, "ascii_tokens": ascii_tokens,
                   "casefold_tokens": casefold_tokens}
            matcher_cache[val] = row
        return row

    def _search_value(text: str, val: str) -> tuple[int, int] | None:
        """First exact/semantic match span, using a fast ASCII literal scan before regex compilation."""
        row = _get_matcher(val)
        simple = row["simple"]
        if simple is not None:
            folded = _ascii_folded(text)
            if folded is not None:
                pos = folded.find(simple)
                if pos >= 0:
                    return pos, pos + len(simple)
                if not row["semantic"]:
                    return None
        elif not row["synonyms"] and val.isascii():
            folded = _ascii_folded(text)
            if folded is not None:
                tokens = sorted(row["ascii_tokens"], key=len, reverse=True)
                if any(token and folded.find(token) < 0 for token in tokens[:2]):
                    return None
        if not row["synonyms"] and _literal_tokens_missing(text, row):
            return None
        if not row["compiled"]:
            row["rx"] = _answer_provenance_rx(val)
            row["compiled"] = True
        rx = row["rx"]
        match = rx.search(text) if rx is not None else None
        return match.span() if match is not None else None

    def _search_exact_value(text: str, val: str) -> tuple[int, int] | None:
        """First folded-whitespace/case match for the answer literal itself, never a provenance synonym."""
        row = _get_matcher(val)
        simple = row["simple"]
        if simple is not None:
            folded = _ascii_folded(text)
            if folded is not None:
                pos = folded.find(simple)
                return (pos, pos + len(simple)) if pos >= 0 else None
        elif val.isascii():
            folded = _ascii_folded(text)
            if folded is not None:
                tokens = sorted(row["ascii_tokens"], key=len, reverse=True)
                if any(token and folded.find(token) < 0 for token in tokens[:2]):
                    return None
        if _literal_tokens_missing(text, row):
            return None
        if not row["exact_compiled"]:
            row["exact_rx"] = _folded_answer_rx(val)
            row["exact_compiled"] = True
        rx = row["exact_rx"]
        match = rx.search(text) if rx is not None else None
        return match.span() if match is not None else None

    def _in_text(text: str, val: str) -> bool:
        return _search_value(text, val) is not None

    # Record the earliest match end offset in `base` for every initially-visible value:
    # any value with end <= head_keep is guaranteed to remain in `base[:head_keep]` without rescanning.
    initially_visible: list[tuple[str, int]] = []
    missing: list[str] = []
    classified_values = _stratified_provenance_values(values, MAX_CLASSIFIED_PROVENANCE_VALUES)
    for value in classified_values:
        span = _search_exact_value(base, value)
        if span is not None:
            initially_visible.append((value, span[1]))
        else:
            missing.append(value)
    if not missing:
        return base
    if len(missing) > MAX_MISSING_PROVENANCE_SEARCHES:
        missing = _stratified_provenance_values(missing, MAX_MISSING_PROVENANCE_SEARCHES)

    # Sort descending by end offset so checking evicted values only inspects the tail that crosses `head_keep`.
    initially_visible.sort(key=lambda pair: pair[1], reverse=True)
    snippet_cache: dict[tuple[str, bool], str] = {}
    scan_chars_used = 0

    def _bounded_source_search(src: str, value: str, *, exact: bool) -> tuple[int, int] | None:
        """Search at most the remaining provenance scan budget of *src* for one scalar."""
        nonlocal scan_chars_used
        remaining = MAX_MISSING_PROVENANCE_SCAN_CHARS - scan_chars_used
        if remaining <= 0:
            return None
        limit = min(len(src), remaining)
        scan_text = src if limit == len(src) else src[:limit]
        span = (_search_exact_value(scan_text, value) if exact else _search_value(scan_text, value))
        scan_chars_used += span[1] if span is not None else limit
        return span

    def _find_snippet(value: str, *, exact: bool = False) -> str:
        key = (value, exact)
        if key in snippet_cache:
            return snippet_cache[key]
        res = ""
        for src in (final_text, full_source):
            if not src:
                continue
            span = _bounded_source_search(src, value, exact=exact)
            if span is None:
                continue
            start, end = span
            radius = PAGE_EXCERPT_ANSWER_WINDOW_CHARS
            max_line_len = (end - start) + (2 * radius)
            earliest_start = max(0, end - max_line_len)
            before = src.rfind("\n", max(0, earliest_start - 1), start)
            line_start = before + 1 if before >= 0 else 0 if end <= max_line_len else -1
            after = src.find("\n", end, min(len(src), start + max_line_len + 1))
            line_end = after if after >= 0 else len(src)
            if line_start >= 0 and 0 < line_end - line_start <= max_line_len:
                res = src[line_start:line_end].strip("\r\n")
            else:
                res = src[max(0, start - radius):min(len(src), end + radius)].strip("\r\n")
            if res:
                break
        snippet_cache[key] = res
        return res
    if len(values) > MAX_CLASSIFIED_PROVENANCE_VALUES:
        # Beyond the classification cap some initially-visible scalars are necessarily unsampled. Trimming the
        # head could evict one of those unchecked scalars, so the bounded public text keeps the head byte-for-byte
        # intact. Missing-value windows found in the bounded sample are returned as separate evidence slots.
        if deferred_out is not None:
            deferred_seen: set[str] = set()
            for value in missing:
                snippet = _find_snippet(value)
                if not snippet or snippet in deferred_seen:
                    continue
                deferred_seen.add(snippet)
                row = {"value": value, "excerpt": snippet}
                if row not in deferred_out:
                    deferred_out.append(row)
                if len(deferred_out) >= PAGE_EVIDENCE_EXCERPT_MAX_ITEMS:
                    break
        return base

    chosen: list[str] = []
    seen: set[str] = set()
    chosen_suffix_len = 0
    failed_min_len: int | None = None

    def _render(snippets: list[str]) -> str:
        if not snippets:
            return base
        suffix = separator + separator.join(snippets)
        head_keep = max(0, budget - len(suffix))
        return base[:head_keep] + suffix

    eviction_index = 0
    protected_visible: set[str] = set()
    repair_cap = 64

    def _fit_with_visible_values(snippets: list[str], snippet_seen: set[str], suffix_len: int,
                                 evict_index: int, protected: set[str]):
        """Monotonic bounded anti-eviction repair; each committed visible value is examined once."""
        repairs = 0
        head_keep = max(0, budget - suffix_len)
        while evict_index < len(initially_visible) and initially_visible[evict_index][1] > head_keep:
            vis = initially_visible[evict_index][0]
            evict_index += 1
            if vis in protected:
                continue
            suffix_text = separator + separator.join(snippets)
            if _search_exact_value(suffix_text, vis) is not None:
                protected.add(vis)
                continue
            vis_snip = _find_snippet(vis, exact=True)
            if (not vis_snip or vis_snip in snippet_seen
                    or _search_exact_value(vis_snip, vis) is None):
                return None
            snippets.append(vis_snip)
            snippet_seen.add(vis_snip)
            suffix_len += len(separator) + len(vis_snip)
            repairs += 1
            # Dense archive rows cannot all be moved from head to suffix: doing so exposes the previous row
            # and cascades. Bound that pathological repair chain; the candidate is skipped instead, preserving
            # both the never-evict invariant and linear large-table behavior.
            if repairs > repair_cap or suffix_len > budget:
                return None
            protected.add(vis)
            head_keep = max(0, budget - suffix_len)
        if suffix_len > budget:
            return None
        return snippets, snippet_seen, suffix_len, evict_index, protected

    # Never evict a value that was already visible in `base`. eviction_index moves only forward because
    # head_keep is monotone as accepted snippets are appended; failed trials copy rather than mutate it.
    for value in missing:
        if chosen_suffix_len + len(separator) >= budget:
            break
        snippet = _find_snippet(value)
        if not snippet or snippet in seen:
            continue
        if failed_min_len is not None and len(snippet) >= failed_min_len:
            continue
        trial = list(chosen) + [snippet]
        trial_seen = set(seen) | {snippet}
        trial_suffix_len = ((len(separator) + len(snippet)) if not chosen
                            else chosen_suffix_len + len(separator) + len(snippet))
        if trial_suffix_len > budget:
            failed_min_len = len(snippet) if failed_min_len is None else min(failed_min_len, len(snippet))
            continue
        fitted = _fit_with_visible_values(trial, trial_seen, trial_suffix_len,
                                          eviction_index, set(protected_visible))
        if fitted is not None:
            chosen, seen, chosen_suffix_len, eviction_index, protected_visible = fitted
            failed_min_len = None
        else:
            failed_min_len = len(snippet) if failed_min_len is None else min(failed_min_len, len(snippet))
    return _render(chosen)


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



def _request_sends_slot(req: Any) -> bool:
    """Whether the browser capture marked a request as carrying a task slot value."""
    if isinstance(req, dict):
        return bool(req.get("sends_slot") or req.get("slot") or req.get("carries_slot"))
    if isinstance(req, (list, tuple)) and len(req) >= 4:
        return bool(req[3])
    return False


def request_kind(req: Any) -> str:
    """Optional audited request class assigned by the browser runtime (never inferred from the URL alone)."""
    if isinstance(req, dict):
        return str(req.get("kind") or "").strip().casefold()
    if isinstance(req, (list, tuple)) and len(req) >= 5:
        return str(req[4] or "").strip().casefold()
    return ""


def request_is_telemetry(req: Any) -> bool:
    """A runtime-classified passive telemetry write that provably carries no task slot value."""
    if request_kind(req) != "telemetry":
        return False
    if isinstance(req, dict):
        return not bool(req.get("sends_slot") or req.get("slot") or req.get("carries_slot"))
    if isinstance(req, (list, tuple)) and len(req) >= 4:
        return not bool(req[3])
    return True


def request_is_form_navigation(req: Any) -> bool:
    """A runtime-classified benign POST form navigation: a reversible read, never an external write."""
    return request_kind(req) == "form_navigation"


def request_is_session_operation(req: Any) -> bool:
    """A runtime-classified reversible browser-session operation, never a site content write."""
    return request_kind(req) == "session_operation"


def request_is_passive_classification(req: Any) -> bool:
    """Positive capture classifications that are not writes for read-only evidence eligibility."""
    return request_is_telemetry(req) or request_is_form_navigation(req) or request_is_session_operation(req)


_PASSIVE_TRACKER_ENDPOINTS = (
    ("termly.io", r"(?:^|/)api/v\d+/snippets/websites/[^/?#]+/statistics(?:[/?#]|$)|(?:^|/)(?:collect|consent|track)(?:[/?#]|$)"),
    ("googlesyndication.com", r"(?:^|/)(?:ccm/collect|pagead/|collect)(?:[/?#]|$)"),
    ("google-analytics.com", r"(?:^|/)(?:g/collect|j/collect|mp/collect|collect)(?:[/?#]|$)"),
    ("googletagmanager.com", r"(?:^|/)collect(?:[/?#]|$)"),
    ("doubleclick.net", r"(?:^|/)(?:activity|collect|pixel)(?:[/?#]|$)"),
    ("facebook.net", r"(?:^|/)tr(?:[/?#]|$)"),
    ("clarity.ms", r"(?:^|/)collect(?:[/?#]|$)"),
    ("hotjar.com", r"(?:^|/)(?:collect|api/v\d+/client)(?:[/?#]|$)"),
    ("mixpanel.com", r"(?:^|/)(?:track|engage)(?:[/?#]|$)"),
    ("segment.io", r"(?:^|/)v\d+/(?:track|page|screen)(?:[/?#]|$)"),
    ("sentry.io", r"(?:^|/)api/\d+/envelope(?:[/?#]|$)"),
)


def _host_is_or_under(host: str, suffix: str) -> bool:
    host = str(host or "").strip().rstrip(".").casefold()
    suffix = str(suffix or "").strip().rstrip(".").casefold()
    return bool(host and suffix) and (host == suffix or host.endswith("." + suffix))


_EXACT_TRACKER_ENDPOINTS = {
    # www. is canonicalized away before lookup; subdomains such as ads./script. are deliberately excluded.
    "google.com": ("/ccm/collect", "/rmkt/collect/"),
    "facebook.com": ("/tr", "/tr/"),
}


def _exact_tracker_endpoint(host: str, path: str) -> bool:
    prefixes = _EXACT_TRACKER_ENDPOINTS.get(host)
    if not prefixes:
        return False
    for prefix in prefixes:
        if prefix.endswith("/"):
            if path.startswith(prefix):
                return True
        elif path == prefix or path.startswith(prefix + "/"):
            return True
    return False


def _registrable_domain(host: str) -> str:
    parts = str(host or "").strip().rstrip(".").casefold().split(".")
    two_level = {"co.uk", "ac.uk", "org.uk", "gov.uk", "com.au", "co.jp", "co.nz"}
    return ".".join(parts[-3:]) if ".".join(parts[-2:]) in two_level else ".".join(parts[-2:])


def _url_or_site_parts(value: Any):
    text = str(value or "").strip()
    if not text:
        return None
    if "://" not in text:
        text = "https://" + text.split("#", 1)[0]
    try:
        parts = urlsplit(text)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    return parts


def url_is_third_party_tracker(url: Any, page_or_site: Any = None) -> bool:
    """Whether *url* matches a positively identified third-party ad/analytics/consent tracker endpoint
    outside *page_or_site*'s registrable domain."""
    if not isinstance(url, str) or not url.strip():
        return False
    try:
        target = urlsplit(url)
    except ValueError:
        return False
    if target.scheme not in ("http", "https") or not target.netloc:
        return False
    page = _url_or_site_parts(page_or_site)
    if page is None:
        return False
    target_host = _host_key(target.netloc)[0]
    page_host = _host_key(page.netloc)[0]
    if _registrable_domain(target_host) == _registrable_domain(page_host):
        return False
    path = str(target.path or "/").casefold()
    if _exact_tracker_endpoint(target_host, path):
        return True
    for suffix, pattern in _PASSIVE_TRACKER_ENDPOINTS:
        if _host_is_or_under(target_host, suffix) and re.search(pattern, path, re.I):
            return True
    return False


def request_is_passive_third_party_tracker(req: Any, page_or_site: Any = None) -> bool:
    """A positively identified passive consent/ad/analytics POST outside the target site.

    This is intentionally narrower than "third-party POST": both the host and the endpoint shape
    must identify a tracker/consent beacon, the request must be outside the page's site, and the
    capture must not say it carries a task slot value. Unknown or unclassified writes stay writes.
    """
    method = url = None
    if isinstance(req, dict):
        method, url = req.get("method"), req.get("url")
    elif isinstance(req, (list, tuple)) and len(req) >= 2:
        method, url = req[0], req[1]
    if method is None or url is None or str(method).upper() in _READ_METHODS:
        return False
    if _request_sends_slot(req):
        return False
    return url_is_third_party_tracker(str(url), page_or_site)


def request_is_write_for_read_only(req: Any, page_or_site: Any = None) -> bool:
    """Whether one captured non-read request is a write for read-only plan eligibility."""
    method = None
    if isinstance(req, dict):
        method = req.get("method")
    elif isinstance(req, (list, tuple)) and req:
        method = req[0]
    if method is None or str(method).upper() in _READ_METHODS:
        return False
    if request_is_passive_classification(req):
        return False
    return not request_is_passive_third_party_tracker(req, page_or_site)


def _normalised_requests(raw_log: Any) -> list[dict[str, str]]:
    if not isinstance(raw_log, (list, tuple)):
        return []
    out: list[dict[str, str]] = []
    for req in raw_log:
        parts = _raw_request_parts(req)
        if parts is None:
            continue
        method, url, _navigation = parts
        row = {"method": method, "url": url}
        kind = request_kind(req)
        if kind:
            row["kind"] = kind
        if isinstance(req, dict):
            for flag in ("sends_slot", "slot", "carries_slot"):
                if req.get(flag) is not None:
                    row[flag] = req.get(flag)
        elif isinstance(req, (list, tuple)) and len(req) >= 4 and bool(req[3]):
            row["sends_slot"] = True
        out.append(row)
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

    approval_overrun = bool(out.get("approval_overrun")
                            or (isinstance(out.get("last_run"), dict) and out["last_run"].get("approval_overrun")))
    if out.get("blocked_policy"):
        status = "blocked_policy"
    elif approval_overrun:
        status = "failed"
    elif out.get("external"):
        status = "external"
    elif out.get("needs_sign_in"):
        status = "needs_sign_in"
    elif out.get("infra_error"):
        status = "failed"
    elif out.get("verified") and out.get("ok_run"):
        status = "ok"
    elif out.get("shots") or out.get("errors"):
        status = "abstained"
    else:
        status = "failed"

    output = out.get("answer") if status == "ok" else None
    view = _merged_run_view(out)
    evidence = {}
    final_text_export = None
    deferred_text_rows: list[dict] = []
    if isinstance(view.get("final_text"), str):
        final_text_base = str(view["final_text"])[:FINAL_TEXT_EXPORT_CHARS]
        final_text_export = _final_text_with_answer_provenance(
            output, view.get("final_text"), view.get("full_text"), deferred_out=deferred_text_rows)
        if final_text_export != final_text_base:
            evidence["page_excerpt"] = final_text_export
    for key in ("downloads", "evidence", "computation", "final_inputs"):
        if view.get(key):
            evidence[key] = view[key]
    if out.get("infra_error"):
        evidence["infra_error"] = True
        evidence["infra_kind"] = str(out.get("infra_kind") or view.get("infra_kind") or "unknown")
        if (out.get("not_dispatched") or view.get("not_dispatched")) and not _request_evidence(out)[0]:
            evidence["not_dispatched"] = True
            evidence["requests"] = []
        try:
            evidence["infra_restarts"] = int(out.get("infra_restarts") or view.get("infra_restarts") or 0)
        except (TypeError, ValueError):
            evidence["infra_restarts"] = 0
    try:
        usd_held = float(out.get("usd_held") or 0.0)
    except (TypeError, ValueError):
        usd_held = 0.0
    if math.isfinite(usd_held) and usd_held > 0:
        evidence["usd_held"] = round(usd_held, 6)
    last_run = out.get("last_run") if isinstance(out.get("last_run"), dict) else {}
    existing_evidence = view.get("evidence") if isinstance(view.get("evidence"), dict) else {}
    navigation_scope, exact_navigation_scope = _scoped_navigation_hosts(spec, step, out, view, site)
    existing_visited_values = (existing_evidence.get("visited_urls"), last_run.get("visited_urls"),
                               out.get("visited_urls"))
    observed_navigation = _observed_navigation_urls(out, existing_visited_values, view.get("final_url"),
                                                    navigation_scope, exact_navigation_scope)
    visited_urls = _merge_navigation_provenance_urls(
        existing_visited_values,
        observed_navigation,
        view.get("final_url"),
        limit=None,
    )
    host_sample_urls: list[str] = []
    for raw_hosts in (existing_evidence.get("visited_host_urls"), last_run.get("visited_host_urls"),
                      out.get("visited_host_urls")):
        if isinstance(raw_hosts, (list, tuple)):
            for u in raw_hosts:
                canon_u = _canonical_navigation_url(u)
                if canon_u and canon_u not in host_sample_urls:
                    host_sample_urls.append(canon_u)
    operator_scope_violation_msg: str | None = None
    if (visited_urls or host_sample_urls) and navigation_scope.get("operator_present"):
        op_groups = navigation_scope.get("operator_groups") or []
        all_checked = list(dict.fromkeys(visited_urls + host_sample_urls))
        off_envelope_urls = [
            url for url in all_checked
            if not (op_groups and all(_navigation_host_in_scope(url, group, exact_hosts=exact_navigation_scope)
                                      for group in op_groups))
        ]
        if off_envelope_urls:
            evidence["operator_scope_violation_urls"] = off_envelope_urls
            status = "failed"
            output = None
            operator_scope_violation_msg = (
                f"observed navigation crossed operator_allowed_hosts: {', '.join(off_envelope_urls[:3])}"
            )
        off_set = set(off_envelope_urls)
        visited_urls = [url for url in visited_urls if url not in off_set]
    visited_urls = _cap_navigation_urls(visited_urls, view.get("final_url"), 50)
    if visited_urls:
        evidence["visited_urls"] = visited_urls
    if output is not None:
        json_rows = view.get("json_exact_matches")
        if isinstance(json_rows, (list, tuple)) and json_rows:
            entries = list(evidence.get("evidence") or [])
            seen_json = {(str(e.get("url") or ""), str(e.get("path") or ""), str(e.get("value") or ""))
                         for e in entries if isinstance(e, dict) and e.get("label") == "json_exact_match"}
            for row in json_rows:
                if not isinstance(row, dict) or not isinstance(row.get("value"), str):
                    continue
                key = (str(row.get("url") or ""), str(row.get("path") or ""), row["value"])
                if key in seen_json:
                    continue
                seen_json.add(key)
                entries.append({"label": str(row.get("kind") or "json_exact_match"),
                                "quote": _json_visible(row["value"]),
                                "value": row["value"], "url": key[0], "path": key[1] or "$"})
                count = sum(1 for e in entries
                            if isinstance(e, dict) and str(e.get("label") or "").endswith("json_exact_match"))
                if count >= PAGE_EVIDENCE_EXCERPT_MAX_ITEMS:
                    break
            evidence["evidence"] = entries
        page_rows = answer_page_evidence_excerpts(output, view, allowed_host=site or step.site or view.get("final_url"))
        if page_rows:
            entries = list(evidence.get("evidence") or [])
            seen_quotes = {(str(e.get("url") or ""), str(e.get("quote") or ""))
                           for e in entries if isinstance(e, dict)}
            for row in page_rows:
                key = (row["url"], row["excerpt"])
                if key in seen_quotes:
                    continue
                seen_quotes.add(key)
                entries.append({"label": "page excerpt", "quote": row["excerpt"], "value": None, "url": row["url"]})
            evidence["evidence"] = entries
        pre_rows = answer_pre_block_evidence_excerpts(output, view, allowed_host=site or step.site or view.get("final_url"))
        if pre_rows:
            entries = list(evidence.get("evidence") or [])
            seen_quotes = {(str(e.get("url") or ""), str(e.get("quote") or ""))
                           for e in entries if isinstance(e, dict)}
            for row in pre_rows:
                key = (row["url"], row["excerpt"])
                if key in seen_quotes:
                    continue
                seen_quotes.add(key)
                item = {"label": "preformatted block line (exact whitespace)", "quote": row["excerpt"],
                        "value": None, "url": row["url"]}
                if row.get("selector"):
                    item["selector"] = row["selector"]
                entries.append(item)
            evidence["evidence"] = entries
        if deferred_text_rows:
            entries = list(evidence.get("evidence") or [])
            seen_quotes = {(str(e.get("url") or ""), str(e.get("quote") or ""))
                           for e in entries if isinstance(e, dict)}
            final_url = str(view.get("final_url") or "")
            for row in deferred_text_rows:
                key = (final_url, str(row.get("excerpt") or ""))
                if not key[1] or key in seen_quotes:
                    continue
                seen_quotes.add(key)
                entries.append({"label": "page excerpt", "quote": row["excerpt"], "value": None, "url": final_url})
                if sum(1 for e in entries if isinstance(e, dict) and e.get("label") == "page excerpt") >= PAGE_EVIDENCE_EXCERPT_MAX_ITEMS:
                    break
            evidence["evidence"] = entries
    requests, requests_overflow = _request_evidence(out)
    if requests:
        evidence["requests"] = requests
    elif _request_logs(out) and not (
        out.get("requests_lost")
        or out.get("requests_truncated")
        or last_run.get("requests_truncated")
        or out.get("request_audit_incomplete")
        or last_run.get("request_audit_incomplete")
    ):
        evidence["requests"] = []
    redirect_chain, redirects_overflow = _redirect_chain_evidence(out)
    if redirect_chain:
        evidence["redirect_chain"] = redirect_chain
    errors = _error_list(out.get("errors"))
    if operator_scope_violation_msg and operator_scope_violation_msg not in errors:
        errors.insert(0, operator_scope_violation_msg)
    if out.get("infra_error") and not any("infrastructure failure" in e or "INFRA_" in e for e in errors):
        detail = str(view.get("error") or "browser/worker infrastructure failure")
        errors.insert(0, f"infrastructure failure ({evidence['infra_kind']}): {detail}")
    if requests_overflow or redirects_overflow or out.get("requests_truncated") or last_run.get("requests_truncated"):
        # Fail closed: downstream safety must treat an incomplete request audit as unverifiable, not as clean.
        evidence["requests_truncated"] = True
        errors.append(REQUEST_AUDIT_TRUNCATED)
    if approval_overrun:
        evidence["approval_overrun"] = True
        overrun_error = "approval overrun: max_external_operations reached; further external writes were aborted"
        if overrun_error not in errors:
            errors.insert(0, overrun_error)
    is_read_only_step = step.effect_class == "read_only"
    side_effects = observed_side_effects(view, read_only=is_read_only_step)
    if bool(view.get("write_observed") or any(e.get("kind") == "http_write" for e in side_effects)):
        evidence["write_observed"] = True
    identity = view.get("identity_evidence")
    if out.get("verified") and out.get("ok_run") and isinstance(identity, dict) and identity.get("bound"):
        bindings = identity.get("bindings") if isinstance(identity.get("bindings"), list) else []
        first = next((b for b in bindings if isinstance(b, dict)), {})
        token = str(identity.get("target_token") or first.get("target_token") or "")
        path = str(identity.get("path") or first.get("path") or "")
        evidence["identity_bound"] = True
        evidence["identity_target"] = token
        evidence["identity_path"] = path
        evidence["target_token"] = token
        evidence["evidence_path"] = path
        if bindings:
            evidence["identity_bindings"] = bindings
    absence = view.get("verified_absence") if isinstance(view.get("verified_absence"), dict) else None
    if absence is None and isinstance(out.get("verified_absence"), dict):
        absence = out.get("verified_absence")
    if absence and out.get("verified"):
        evidence["absence_verified"] = True
        evidence["absence_scope"] = absence.get("scope")
        evidence["absence_quote"] = absence.get("evidence_span")
        evidence["absence_target"] = absence.get("query")
        evidence["absence_url"] = absence.get("url") or view.get("final_url")
    external_block = out.get("external_block") if isinstance(out.get("external_block"), dict) else None
    if external_block is None and isinstance(view.get("external_block"), dict):
        external_block = view.get("external_block")
    if external_block:
        evidence["external_block"] = dict(external_block)
        if external_block.get("status") is not None:
            evidence["external_status"] = external_block.get("status")
        if external_block.get("url"):
            evidence["external_url"] = external_block.get("url")
    timing = out.get("timing_s")
    external = out.get("external")

    receipt = ExecutionReceipt(
        task_id=step.id,
        site=site or step.site or "",
        task_kind=step.task_kind,
        effect_class=step.effect_class,
        status=status,
        verified=bool(out.get("verified")) and operator_scope_violation_msg is None,
        output=output,
        output_type=infer_output_type(output),
        final_url=view.get("final_url"),
        final_title=view.get("final_title"),
        final_text=final_text_export,
        final_template=view.get("final_template") or view.get("shape_template"),
        mapped=bool((out.get("automap") or {}).get("mapped") or out.get("mapped")),
        session_id=view.get("session_id") or step.session_id,
        session_alive=bool(view.get("session_alive")),
        side_effects=side_effects,
        script_actions=definite_script_actions(view),
        script_opaque_calls=opaque_script_calls(view),
        evidence=evidence,
        record_identity=(dict(out["record_identity"]) if isinstance(out.get("record_identity"), dict)
                         else dict(view["record_identity"]) if isinstance(view.get("record_identity"), dict) else None),
        reuse_tier=out.get("reuse") or out.get("reuse_tier"),
        llm_calls=float(out.get("llm_calls") or 0.0),
        usd=float(out.get("usd") or 0.0),
        latency_s=float(out.get("latency_s") or 0.0),
        timing_s=dict(timing) if isinstance(timing, dict) else {},
        errors=errors,
        external=external if isinstance(external, str) else None,
    )
    if isinstance(view.get("final_text"), str):
        receipt._raw_final_text = str(view["final_text"])
    return receipt
