"""Core Plan → Execute → Observe/Reason → Replan loop for the Atlas compass."""
from __future__ import annotations

import ast
import copy
import inspect
import json
import re
import threading
import time
from concurrent.futures import (FIRST_COMPLETED, Future, ThreadPoolExecutor, TimeoutError as FutureTimeoutError,
                                wait)
from dataclasses import replace as dataclass_replace
from typing import Any, Callable
from urllib.parse import urlparse

from .. import auth, llm, providers, runtime, scriptgen, store
from ..compass_defaults import DEFAULT_COMPASS_MODEL
from ..contract import ExecutionReceipt, StepSpec, output_contract_key, request_is_write_for_read_only
from .compute import ComputeError, MAX_TOTAL_CELLS, evaluate, _path_parts, _path_value_or_default
from .models import (AUDIT_TRUNCATED_ERROR, TERMINAL_ACTIONS, GoalSpec, StepTrace, CompassAction, CompassResult,
                     receipt_public_dict, receipt_usd_held)
from . import actions_api, diagnostics, plan_cache
from .safety import (BudgetTracker, Budgets, commit_block_reason, default_start_url,
                     effective_effect_class, external_commit_intent, normalize_host,
                     parse_authority, validate_start_url)
from .site_registry import SiteRegistry

from .safety import GrantedScope, check_scope, classify_effect


PLANNER_SYSTEM = """You are the planning and reasoning stage of Atlas Compass.
Atlas executes browser leaf steps separately and returns verified execution receipts. You do not browse directly,
do not write browser code, and never use parametric memory for facts that must come from the web.

Return exactly one JSON object of the form {"actions": [ ... ]}. No prose, markdown, or code fences.

Action types:
1. {"type":"inspect_site","id":"inspect-1","host":"<host>"} — read Atlas's local capability store for a host.
   Use this before the first step on a host when you do not already have a fresh capability report.
2. {"type":"ensure_map","id":"map-1","host":"<host>","start_url":"<optional url>","stale":false} — create or refresh
   a first-contact map only when inspection says the host is unmapped or the needed capability is missing/stale.
3. {"type":"run_step","id":"step-1","task":"<atomic browser task>","site":"<host>","start_url":"<optional url>",
   "task_kind":"extract_value|extract_records|navigate|mutate",
   "effect_class":"read_only|session_write|external_commit",
   "output_schema":{},"postcondition":{},"session":"<optional label>","depends_on":["step-0"]}
   For extract_records, output_schema may use {"fields":["name","amount"],"field_types":{"name":"string","amount":"number"},"min_items":1,"max_items":100,
   "strict_fields":true}; declare field_types for every numeric or boolean field. postcondition may use url_contains, url_regex, text_contains, not_text_contains, min_items
   or max_items. Make each step atomic. Use extract_records for tables/lists. Use mutate only for in-session changes. Use
   external_commit only for irreversible outside-world submission/payment/deletion/sending. Reuse the same session
   label only when later browser state genuinely depends on an earlier step. The context lists active session labels/ids.
4. {"type":"call_action","id":"step-1","action_id":"<id from inspect_site>","params":{"<slot>":"<value>"},"depends_on":["step-0"]}
   Call a verified stored action directly. Prefer this whenever a listed callable action fits. Params are the data
   that vary between uses (never pagination arithmetic or filtering). Exact donor params are fastest; new params still
   run the same verified script with full binding and verification. You may emit several independent call_actions in one turn.
5. {"type":"create_action","id":"make-1","site":"<host>","start_url":"<optional url>","task":"<medium-grain data-returning browser task>",
   "task_kind":"extract_value|extract_records|navigate|mutate","output_schema":{},"params":{"<slot>":"<verbatim value>"},
   "depends_on":["step-0"]}
   Create a reusable verified action when no listed action fits. Declare only words that genuinely vary and copy their
   values verbatim from task/start_url. It first ensures the map, then writes and verifies the action. Prefer medium-grain
   actions that return all needed records or all metadata fields for one page; never create micro-steps such as "click X"
   or "read one cell". Arithmetic, filtering, ranking and comparison belong in compute, never inside an action.
6. {"type":"compute","id":"calc-1","expression":"<safe expression>","inputs":{"name":"@step-1.output"},
   "depends_on":["step-1"]} — deterministic arithmetic/comparison/sorting over verified values. Supported functions:
   len, sum, min, max, sorted, round, abs, int (including int(s, base) such as int(s, 16)), float, str, bool, list,
   pluck, where, first, join, get, lower, upper, strip, split, any, all, zip, enumerate, date_iso, date_diff_days.
   For sorted/min/max/sum, key may be a field-path string; pluck(rows, "field") extracts a field list,
   where(rows, "field", "<", value) filters, and get(row, "field", None) reads an optional field cleanly.
   extract_records output is a top-level list: reference it as @step.output, then index or aggregate its records in compute.
7. {"type":"finish","id":"finish","result":<final JSON result>,"sources":["step-1","calc-1"]} — only when every web
   fact in result is grounded in successful verified receipts or computes derived from them.
8. {"type":"abstain","id":"abstain","result":{"found":false},"reason":"<why>"} — when evidence is missing, blocked,
   external, or not found. Never invent a value.
9. {"type":"request_approval","id":"approval","reason":"<what needs approval>"} — for an external commit when the
   caller has not explicitly approved commits.

References and dependencies:
- "depends_on" names action ids that must complete successfully first. References imply dependencies even when depends_on is omitted. Action ids must be unique across the whole run.
- Exact strings like "@step-1" or "@step-1.output" in inputs/result/task/start_url are replaced with that action's
  verified output. Nested paths such as "@step-1.output.items.0.price" are supported.
- "{{step-1.output}}" may be embedded inside a longer task string.
- A reference may only point to a successful earlier action. If it cannot resolve, the action will not execute.

Planning rules:
- Prefer callable verified actions shown by inspect_site. Use call_action when one fits, create_action when no action fits but the capability is reusable, and run_step only for one-off leaf work. Map a host only when needed.
- Batch work aggressively: emit every independent leaf step in the same turn. Use dependencies only when a later
  action genuinely needs an earlier output or browser state. Do not spend extra turns on independent reads.
- Check "already_verified_facts" before planning a leaf. Never ask again for data already verified there.
- "required_output_coverage" is the closure table for the goal's requested output keys. Once every required key
  is covered by a verified fact or grounded compute, compute any remaining derived values and emit finish in that
  same turn. Never re-extract a field that is already verified; use the receipt already in context.
- A leaf/action should extract raw page data at medium grain: all needed records on a list page, or all needed metadata fields for one detail page. Do arithmetic, filtering, comparisons and ranking in a compute action, never inside an action.
- Once compute over verified receipts is enough to answer, emit finish immediately in that same planning turn.
- To name a winner or group label, prefer selecting a field of the winning verified record (for example,
  rowA["title"] if a > b else rowB["title"]); that form stays grounded through receipt origins. Quoted labels
  that appear verbatim in the goal are a fallback for a two-way comparison, never a substitute for evidence.
- When a field is present only on some records, do not make it a required typed field on every record; extract the always-present fields and ask for the sparse marker as a separate list or an optional string field.
- After a leaf abstains or fails, never repeat the same request. Any retry on the same page must materially change
  the request, for example fewer fields or raw records instead of an aggregate; otherwise choose another evidence path.
- Do not emit more actions than needed. Replan after observing receipts only when the next action depends on what was found.
- After a failed mutating step, never repeat it unchanged. Use the automatic/read-only observation in the transcript and
  decide whether a different, justified step is appropriate.
- If a receipt is failed, abstained, external, blocked, or unverified, either choose a genuinely different evidence path
  or abstain. Do not fill gaps from memory.
- Final results should be compact JSON using exactly the keys requested by the goal. Include no unsupported extra keys.
  Every final value must be an @reference to verified leaf output or to a compute derived from such output; never copy
  an answer as a fresh literal.
"""


class PlannerError(RuntimeError):
    """The planner response was missing or malformed."""


class PlannerCallBudgetExceeded(RuntimeError):
    """The run's physical planner-call budget is exhausted."""


class ResolutionError(ValueError):
    """An action reference could not be resolved from successful prior values."""


class DeadlineExceeded(RuntimeError):
    """The run's monotonic wall-time deadline expired."""


class PlanReplayError(RuntimeError):
    """A cached plan could not reproduce its verified evidence chain."""

    def __init__(self, message: str, *, action: Any = None, spec: Any = None, receipt: dict[str, Any] | None = None,
                 cache_invalid: bool = True):
        super().__init__(message)
        self.action = action
        self.spec = spec
        self.receipt = receipt if isinstance(receipt, dict) else {}
        self.cache_invalid = cache_invalid


_REF_TEMPLATE_RE = re.compile(r"\{\{\s*@?([A-Za-z0-9_-]+(?:\.[A-Za-z0-9_\-]+)*)\s*\}\}")
_REF_EXACT_RE = re.compile(r"^@([A-Za-z0-9_-]+(?:\.[A-Za-z0-9_\-]+)*)$")
_REF_FULL_TEMPLATE_RE = re.compile(r"^\{\{\s*@?([A-Za-z0-9_-]+(?:\.[A-Za-z0-9_\-]+)*)\s*\}\}$")
_CLAUDE_LEAF_IDS = {"claude-opus-5-5": "claude-opus", "claude-sonnet-5-5": "claude-sonnet"}
LEAF_ACTION_TYPES = frozenset({"run_step", "call_action", "create_action"})
REPLAYABLE_ACTION_TYPES = frozenset({"inspect_site", "ensure_map", "run_step", "call_action", "compute"})
_COMPUTE_INPUT_FUNCTIONS = {
    "len", "sum", "min", "max", "sorted", "round", "abs", "int", "float", "str", "bool", "list",
    "pluck", "where", "first", "join", "get", "lower", "upper", "strip", "split", "any", "all",
    "zip", "enumerate", "date_iso", "date_diff_days",
}


def _callable_accepts_kwarg(func: Callable, name: str) -> bool:
    """Whether a callable explicitly accepts a keyword, including through ``**kwargs``."""
    try:
        params = inspect.signature(func).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(param.name == name or param.kind == inspect.Parameter.VAR_KEYWORD for param in params)


def _default_complete(spec, system: str, prompt: str, json_schema: dict | None = None, timeout_s: float = 180,
                      max_attempts: int | None = None):
    from .. import providers
    kwargs = {}
    if max_attempts is not None and _callable_accepts_kwarg(providers.complete, "max_attempts"):
        kwargs["max_attempts"] = max_attempts
    return providers.complete(spec, system, prompt, json_schema=json_schema, timeout_s=timeout_s, **kwargs)


def _resolve_compass_model(compass_model: Any, triager_model: Any = None) -> Any:
    if compass_model is not None and triager_model is not None and compass_model != triager_model:
        raise ValueError("compass_model and triager_model cannot name different models")
    model = compass_model if compass_model is not None else triager_model
    return DEFAULT_COMPASS_MODEL if model is None else model


def _parse_leaf_model(model: Any) -> tuple[providers.ModelSpec, str, str, str]:
    """Validate the leaf as an executable provider/model pair, never by stripping its provider prefix.

    Returns ``(parsed_spec, leaf_model_id, provider, billing_mode)``. The leaf stack knows OpenAI
    models through ``atlas.llm`` and Claude through the subscription CLI aliases in ``CLAUDE_MODELS``.
    """
    raw = model if isinstance(model, providers.ModelSpec) else str(model or "gpt-6.1-sol").strip()
    if isinstance(raw, str):
        text = raw
        effort_suffix = ""
        if "@" in text:
            text, effort = text.rsplit("@", 1)
            effort_suffix = "@" + effort
        provider_text = None
        model_text = text
        if ":" in text:
            provider_text, model_text = text.split(":", 1)
        short = model_text.strip().lower()
        if short in ("claude-opus", "claude-sonnet") and (provider_text or "claude").strip().lower() == "claude":
            full = short + "-5-5"
            text = (provider_text + ":" if provider_text else "") + full
            raw = text + effort_suffix
    try:
        spec = providers.parse_model_spec(raw)
    except ValueError as e:
        raise ValueError(f"unsupported leaf execution model {model!r}: {e}") from e
    if spec.effort and spec.effort != "medium":
        raise ValueError("leaf effort other than medium is not supported by the current script-generation path")
    if spec.provider == "openai" and spec.model in llm.PRICES:
        return spec, spec.model, "openai", "api"
    if spec.provider == "claude" and spec.model in _CLAUDE_LEAF_IDS:
        leaf_id = _CLAUDE_LEAF_IDS[spec.model]
        if leaf_id in llm.CLAUDE_MODELS:
            return spec, leaf_id, "claude", "subscription"
    raise ValueError(
        f"{spec.provider}:{spec.model} is not executable as an Atlas leaf; use a priced OpenAI model "
        "or claude-opus/claude-sonnet"
    )


def _jsonable(value: Any) -> Any:
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return repr(value)


def _describe_output_shape(value: Any) -> str:
    if isinstance(value, list):
        if value and all(isinstance(item, dict) for item in value):
            keys = sorted({str(key) for item in value[:10] for key in item.keys()})
            return f"list of {len(value)} dicts with fields [{', '.join(keys[:12])}]"
        return f"list of {len(value)}"
    if isinstance(value, dict):
        return "dict with keys [" + ", ".join(map(str, list(value.keys())[:16])) + "]"
    return type(value).__name__


def _shrink(value: Any, *, depth: int = 0, max_depth: int = 5, max_items: int = 24, max_chars: int = 700) -> Any:
    """Bounded JSON-ish rendering for planner context."""
    if isinstance(value, str):
        return value if len(value) <= max_chars else value[:max_chars] + f"…<{len(value) - max_chars} chars>"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if depth >= max_depth:
        return "…"
    if isinstance(value, (list, tuple)):
        out = [_shrink(x, depth=depth + 1, max_depth=max_depth, max_items=max_items, max_chars=max_chars)
               for x in list(value)[:max_items]]
        if len(value) > max_items:
            out.append(f"…<{len(value) - max_items} more items>")
        return out
    if isinstance(value, dict):
        keys = list(value)[:max_items]
        out = {str(k): _shrink(value[k], depth=depth + 1, max_depth=max_depth, max_items=max_items, max_chars=max_chars)
               for k in keys}
        if len(value) > max_items:
            out["…"] = f"{len(value) - max_items} more keys"
        return out
    return repr(value)[:max_chars]


def _clip_text(value: Any, limit: int = 1200) -> str | None:
    """Return text verbatim up to a bounded suffix marker, or None for no text."""
    if value is None:
        return None
    text = str(value)
    if len(text) <= limit:
        return text
    return text[:limit] + f"…<{len(text) - limit} chars>"


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=repr)
    except (TypeError, ValueError):
        return repr(value)


_REQUIRED_KEYS_RE = re.compile(r"\breturn\s+JSON\s+with\s+keys\s*:\s*(.*?)(?:[.\n]|$)", re.I | re.S)
_REQUIRED_KEY_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(")


def required_output_keys(goal: str) -> list[str]:
    """Output keys explicitly requested by a ``Return JSON with keys:`` goal sentence."""
    match = _REQUIRED_KEYS_RE.search(goal or "")
    if not match:
        return []
    keys: list[str] = []
    for key in _REQUIRED_KEY_RE.findall(match.group(1)):
        if key not in keys:
            keys.append(key)
    return keys


def _normalized_field_key(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value).casefold())


def _field_keys_in_value(value: Any) -> set[str]:
    out: set[str] = set()
    if isinstance(value, dict):
        for key, child in value.items():
            out.add(str(key))
            out.update(_field_keys_in_value(child))
    elif isinstance(value, (list, tuple)):
        for child in value:
            out.update(_field_keys_in_value(child))
    return out


def _coverage_record_subjects(row: dict[str, Any], index: int) -> tuple[str, ...]:
    """All structural identity aliases for one record; the row position is the fallback."""
    aliases: list[str] = []
    for key in ("id", "name", "title", "label", "item", "slug", "upc", "sku", "category",
                "period", "date", "year", "season", "month"):
        value = row.get(key)
        if isinstance(value, (str, int, float)) and not isinstance(value, bool) and str(value):
            alias = f"{key}:{value}"
            if alias not in aliases:
                aliases.append(alias)
    return tuple(aliases) or (f"#{index}",)


def _coverage_record_subject(row: dict[str, Any], index: int) -> str | tuple[str, ...]:
    """A row's identity-alias set in one hashable subject token."""
    aliases = _coverage_record_subjects(row, index)
    return aliases[0] if len(aliases) == 1 else aliases


def _coverage_subject_aliases(subject: Any) -> tuple[str, ...]:
    if isinstance(subject, (tuple, frozenset)):
        return tuple(str(alias) for alias in subject)
    if isinstance(subject, list):
        return tuple(str(alias) for alias in subject)
    return (str(subject),) if subject is not None else ("",)


def _coverage_field_entries(value: Any) -> dict[str, set[tuple[str | tuple[str, ...], str]]]:
    """Direct output-field coverage as ``field -> {(subject, canonical value)}``.

    Only top-level object fields, explicit target/result record fields, and direct fields of records
    count as the requested fact.  Nested contexts such as ``related.price`` describe another subject
    and are deliberately not unwrapped into coverage for top-level ``price``.
    """
    entries: dict[str, set[tuple[str, str]]] = {}

    def add(key: Any, subject: str, field_value: Any) -> None:
        if isinstance(field_value, (dict, list, tuple)):
            return
        entries.setdefault(str(key), set()).add((subject, _canonical_json(field_value)))

    def add_row(row: Any, index: int, container_subject: str = "") -> None:
        if not isinstance(row, dict):
            return
        subject = container_subject or _coverage_record_subject(row, index)
        for key, child in row.items():
            add(key, subject, child)

    if isinstance(value, dict):
        for key, child in value.items():
            add(key, "", child)
            key_text = str(key).casefold()
            if isinstance(child, dict) and key_text in {"target", "subject", "result", "record"}:
                for child_key, grandchild in child.items():
                    add(child_key, str(key), grandchild)
            elif isinstance(child, list) and key_text in {"records", "items", "results", "rows"}:
                for index, row in enumerate(child):
                    add_row(row, index)
    elif isinstance(value, (list, tuple)):
        for index, row in enumerate(value):
            add_row(row, index)
    return entries


def _required_key_hits(required: list[str], *candidate_keys: Any) -> set[str]:
    """Exact required-key coverage after punctuation/case normalization."""
    wanted = {_normalized_field_key(key): key for key in required}
    candidates = {_normalized_field_key(key) for keys in candidate_keys for key in keys}
    return {key for norm, key in wanted.items() if norm in candidates}


_SUBJECT_STRUCTURAL_KEYS = {
    "target", "subject", "result", "record", "records", "item", "items", "row", "rows",
    "resultset", "data", "value", "values", "output",
}


def _subject_key_tokens(value: Any) -> list[str]:
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(value or ""))
    return re.findall(r"[a-z0-9]+", text.casefold())


def _subject_key_in_text(key: str, text: str) -> bool:
    """Whether a structured subject key is named as a phrase in the goal text."""
    parts = _subject_key_tokens(key)
    if not parts:
        return False
    needle = "-".join(parts)
    haystack = "-".join(re.findall(r"[a-z0-9]+", (text or "").casefold()))
    return bool(needle and re.search(r"(?<![a-z0-9])" + re.escape(needle) + r"(?![a-z0-9])", haystack))


def _normalized_alnum_token(token: str) -> str:
    """Lowercase one alphanumeric token, ignoring leading zeroes in every digit run."""
    return re.sub(r"\d+", lambda match: match.group(0).lstrip("0") or "0", token.casefold())


def _normalized_alnum_tokens(text: str) -> list[str]:
    return [_normalized_alnum_token(token) for token in re.findall(r"[a-z0-9]+", (text or "").casefold())]


def _label_core_spans(label: str, text: str) -> list[tuple[int, int]]:
    """Token spans whose normalized alphanumeric core equals ``label``'s core.

    Comparing contiguous token spans rather than plain substrings keeps ``PEP 8`` from matching
    ``pep-0080`` while still allowing spelling variants such as ``pep-0008`` and ``PEP-8``.
    """
    label_tokens = _normalized_alnum_tokens(label)
    text_tokens = _normalized_alnum_tokens(text)
    if not label_tokens or not text_tokens:
        return []
    label_core = "".join(label_tokens)
    spans = []
    for start in range(len(text_tokens)):
        for end in range(start + 1, len(text_tokens) + 1):
            if "".join(text_tokens[start:end]) == label_core:
                spans.append((start, end))
    return spans


def _specific_label_matches(labels: set[str] | frozenset[str], text: str) -> set[str]:
    """Labels identified in text, preferring a longer overlapping contestant phrase."""
    matches: list[tuple[str, tuple[int, int]]] = []
    for label in labels:
        for span in _label_core_spans(label, text):
            matches.append((label, span))
    specific = set()
    for label, span in matches:
        contained = any(
            other != label and other_span[0] <= span[0] and span[1] <= other_span[1]
            and other_span != span
            for other, other_span in matches
        )
        if not contained:
            specific.add(label)
    return specific


def _url_path_text(url: str) -> str:
    try:
        parsed = urlparse(url)
    except ValueError:
        return str(url or "")
    if parsed.scheme and parsed.netloc:
        return parsed.path or ""
    return str(url or "").split("?", 1)[0].split("#", 1)[0]


_AUTHORITY_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*(?::([0-9]{1,5}))?$"
)
_AUTH_STATE_RE = re.compile(r"^[A-Za-z0-9_.@+-]{1,64}$")
_GOAL_URL_RE = re.compile(r"\bhttps?://[^\s\"'<>()\[\]{}]+", re.I)
_GOAL_DOMAIN_RE = re.compile(
    r"(?<![\w.@/-])(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}(?::[0-9]{1,5})?(?![\w-])", re.I
)
_DEFAULT_LATE_JOIN_GRACE_S = 120.0
_WRITE_EFFECTS = ("session_write", "external_commit")
_PLANNER_FINAL_URL_MAX_CHARS = 500
_PLANNER_CONTEXT_MAX_CHARS = 24000
_MAX_BLOCKED_HOSTS = 32


def canonical_site(value: Any) -> str:
    """Return a bare lowercase ``host[:port]`` authority, or raise ValueError.

    Accepts a bare authority or an http(s) URL. Rejects userinfo, malformed or out-of-range
    ports, paths and anything Atlas would read as a state-qualified site key (``host#state``).
    Ports follow ``safety.parse_authority``: a URL drops only its own scheme's default port
    (``https://h:443`` is ``h``, ``https://h:80`` is ``h:80``) and a bare authority keeps its port.
    """
    if not isinstance(value, str) or not value.strip():
        raise ValueError("site must be a non-empty host")
    text = value.strip()
    if "://" in text:
        try:
            parsed = urlparse(text)
        except ValueError as e:
            raise ValueError(f"site {value!r} is not a valid URL: {e}") from e
        if parsed.scheme.lower() not in ("http", "https"):
            raise ValueError(f"site {value!r} must be a host or an http(s) URL")
        authority = parsed.netloc
    else:
        authority = text
    authority = authority.lower()
    if auth.SEP in authority or "@" in authority:
        raise ValueError(f"site {value!r} must be a bare host authority without userinfo or state suffix")
    host, sep, port = authority.partition(":")
    host = host.rstrip(".")
    if not _AUTHORITY_RE.match(host + (sep + port if sep else "")):
        raise ValueError(f"site {value!r} must be a bare host[:port] authority")
    try:
        parsed_host, parsed_port, _scheme = parse_authority(text)
    except ValueError as e:
        raise ValueError(f"site {value!r} {e}") from e
    return parsed_host if parsed_port is None else f"{parsed_host}:{parsed_port}"


def canonical_operator_host_pattern(value: Any) -> str:
    """Canonicalize one operator allowlist entry without Compass's site-equivalence rules.

    MCP operator policy is deliberately stricter than Atlas's internal same-site matcher: hosts
    match byte-for-byte after canonicalization, ports remain significant, ``www.`` is never
    stripped, and subdomains are in scope only for an explicit ``*.example.com`` wildcard.
    """
    if not isinstance(value, str) or not value.strip():
        raise ValueError("operator host allowlist entries must be non-empty strings")
    text = value.strip()
    if text.startswith("*."):
        suffix = text[2:]
        if "://" in suffix or "/" in suffix or auth.SEP in suffix or "@" in suffix:
            raise ValueError(f"wildcard host {value!r} must be a bare *.<host>[:port] authority")
        return "*." + canonical_site(suffix)
    return canonical_site(text)


def _split_canonical_host_port(value: str) -> tuple[str, str | None]:
    host, sep, port = value.rpartition(":")
    if sep and host and port.isdigit():
        return host, port
    return value, None


def operator_host_allowed(value: Any, allowed_hosts: tuple[str, ...] | frozenset[str] | set[str] | list[str] | None) -> bool:
    """Whether *value* is inside the exact MCP operator host envelope.

    ``None`` means no operator envelope. Otherwise an exact canonical ``host[:port]`` entry matches
    only itself; an explicit ``*.example.com[:port]`` entry matches descendant subdomains on the
    same canonical port, never the apex unless the apex is also listed separately.
    """
    if allowed_hosts is None:
        return True
    try:
        target = canonical_site(str(value))
    except (TypeError, ValueError):
        return False
    target_host, target_port = _split_canonical_host_port(target)
    for raw_pattern in allowed_hosts:
        try:
            pattern = canonical_operator_host_pattern(str(raw_pattern))
        except (TypeError, ValueError):
            continue
        if pattern.startswith("*."):
            suffix = pattern[2:]
            suffix_host, suffix_port = _split_canonical_host_port(suffix)
            if target_port == suffix_port and target_host.endswith("." + suffix_host):
                return True
        elif target == pattern:
            return True
    return False


def canonical_auth_state(value: Any) -> str | None:
    """A planner-selected sign-in state name, or None for signed out. Never a site-key fragment."""
    if value is None:
        return None
    text = str(value).strip()
    if not text or text == auth.ANON:
        return None
    if auth.SEP in text or not _AUTH_STATE_RE.match(text):
        raise ValueError(f"auth_state {value!r} is not a plain sign-in state name")
    return text


def goal_hosts(goal: str) -> frozenset[str]:
    """Hosts explicitly named in the goal text, as URLs or bare domain names."""
    found: set[str] = set()
    text = goal or ""
    for match in _GOAL_URL_RE.finditer(text):
        try:
            found.add(canonical_site(match.group(0).rstrip(".,;:!?")))
        except ValueError:
            pass
    rest = _GOAL_URL_RE.sub(" ", text)
    for match in _GOAL_DOMAIN_RE.finditer(rest):
        try:
            found.add(canonical_site(match.group(0)))
        except ValueError:
            pass
    return frozenset(found)


# ---------------------------------------------------------------- compute provenance
# A provenance shape mirrors a compute result: "G" (derived from grounded inputs), "C" (planner
# constant only) or "U" (ungrounded/unknown) at a leaf; dict/list where the expression builds a
# literal container, so each output path carries its own provenance.

def _shape_leaves(shape: Any):
    if isinstance(shape, dict):
        for value in shape.values():
            yield from _shape_leaves(value)
    elif isinstance(shape, list):
        for value in shape:
            yield from _shape_leaves(value)
    else:
        yield shape


def _shape_grounded(shape: Any) -> bool:
    """Grounded as a whole only when every leaf value derives from grounded inputs."""
    leaves = list(_shape_leaves(shape))
    return bool(leaves) and all(leaf == "G" for leaf in leaves)


def _shape_leaf_state(shape: Any) -> str:
    leaves = list(_shape_leaves(shape))
    if not leaves:
        return "C"
    if all(leaf == "G" for leaf in leaves):
        return "G"
    if all(leaf == "C" for leaf in leaves):
        return "C"
    return "U"


def _derive(shapes: list[Any]) -> str:
    """Arithmetic over operands: any ungrounded operand taints it; constants may be operands (``p * 100``)."""
    leaves = [leaf for shape in shapes for leaf in _shape_leaves(shape)]
    if any(leaf not in ("G", "C") for leaf in leaves):
        return "U"
    return "G" if "G" in leaves else "C"


def _all_of(shapes: list[Any]) -> str:
    """Selection/aggregation over candidates: grounded only when every candidate is grounded."""
    leaves = [leaf for shape in shapes for leaf in _shape_leaves(shape)]
    if leaves and all(leaf == "G" for leaf in leaves):
        return "G"
    if all(leaf == "C" for leaf in leaves):
        return "C"
    return "U"


def _shape_has_goal_label(shape: Any) -> bool:
    return any(leaf == "L" for leaf in _shape_leaves(shape))


def _shape_replace_goal_labels(shape: Any, replacement: str) -> Any:
    """Replace goal-label leaves, preserving container structure and all non-label provenance."""
    if shape == "L":
        return replacement
    if isinstance(shape, dict):
        return {key: _shape_replace_goal_labels(value, replacement) for key, value in shape.items()}
    if isinstance(shape, list):
        return [_shape_replace_goal_labels(value, replacement) for value in shape]
    return shape


def _shape_after_grounded_selection(shape: Any, selector_shape: Any) -> Any:
    """A goal label becomes evidence only through a grounded selector; otherwise it fails closed."""
    if not _shape_has_goal_label(shape):
        return shape
    return _shape_replace_goal_labels(shape, "G" if _shape_grounded(selector_shape) else "U")


# An origin shape mirrors a value like a provenance shape does, but its leaves are sets of
# receipt-origin paths. ``None`` means the origin cannot be established; an empty frozenset is a
# planner constant with no receipt origin. Container keys/indices are structural, so a field in a
# copied object never degenerates into the union of the whole object.
def _flatten_origin_shape(shape: Any) -> set[str] | None:
    if shape is None:
        return None
    if isinstance(shape, (set, frozenset)):
        return set(shape)
    if isinstance(shape, dict):
        out: set[str] = set()
        for child in shape.values():
            flat = _flatten_origin_shape(child)
            if flat is None:
                return None
            out.update(flat)
        return out
    if isinstance(shape, list):
        out = set()
        for child in shape:
            flat = _flatten_origin_shape(child)
            if flat is None:
                return None
            out.update(flat)
        return out
    return None


def _merge_origin_shapes(shapes: list[Any]) -> frozenset[str] | None:
    out: set[str] = set()
    for shape in shapes:
        flat = _flatten_origin_shape(shape)
        if flat is None:
            return None
        out.update(flat)
    return frozenset(out)


def _origin_path(parts: list[Any]) -> str:
    return ".".join(str(part) for part in parts)


def _origin_shape_from_value(value: Any, parts: list[Any]) -> Any:
    """Per-leaf receipt origins for a value rooted at *parts* in one receipt."""
    if isinstance(value, dict):
        return {str(key): _origin_shape_from_value(child, [*parts, str(key)]) for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [_origin_shape_from_value(child, [*parts, index]) for index, child in enumerate(value)]
    return frozenset({_origin_path(parts)})


def _origin_shape_at(shape: Any, path: list[str]) -> Any:
    """Select an origin sub-path; an opaque leaf is a conservative superset of its sub-paths."""
    cur = shape
    for part in path:
        if isinstance(cur, dict):
            if part not in cur:
                return None
            cur = cur[part]
        elif isinstance(cur, list):
            if not part.isdigit() or int(part) >= len(cur):
                return None
            cur = cur[int(part)]
        elif isinstance(cur, (set, frozenset)):
            return cur
        else:
            return None
    return cur


def _origin_elements(shape: Any, value: Any) -> list[Any]:
    """Element origin shapes for a sequence, using the whole-sequence union only as a superset."""
    if not isinstance(value, (list, tuple)):
        return []
    if isinstance(shape, list) and len(shape) == len(value):
        return list(shape)
    flat = _flatten_origin_shape(shape)
    if flat is None:
        return [None] * len(value)
    return [frozenset(flat)] * len(value)


def _origin_shape_state(shape: Any) -> str:
    if isinstance(shape, (set, frozenset)):
        return "G" if shape else "C"
    if isinstance(shape, (dict, list)):
        if not shape:
            return "C"
        children = shape.values() if isinstance(shape, dict) else shape
        states = [_origin_shape_state(child) for child in children]
        if all(state == "G" for state in states):
            return "G"
        if all(state == "C" for state in states):
            return "C"
    return "U"


def _merge_grounded_origins(shapes: list[Any]) -> frozenset[str] | None:
    out: set[str] = set()
    for shape in shapes:
        flat = _flatten_origin_shape(shape)
        if flat is None:
            return None
        out.update(flat)
    return frozenset(out)


def _matched_element_origin(shape: Any, values: Any, item: Any) -> frozenset[str] | None:
    """Attribute one selected sequence item, merging only genuinely indistinguishable duplicates."""
    elements = _origin_elements(shape, values)
    if not elements:
        return None
    if isinstance(item, (dict, list, tuple)):
        indexes = [i for i, value in enumerate(values) if value is item]
        if not indexes:
            indexes = [i for i, value in enumerate(values) if _same_value(value, item)]
    else:
        indexes = [i for i, value in enumerate(values) if _same_value(value, item)]
    if not indexes:
        return None
    return _merge_origin_shapes([elements[i] for i in indexes])


class _OriginEvaluator:
    """Value-aware per-path origin interpretation of a compute expression.

    Helper parameters such as filter literals and key paths are addressing/selection parameters:
    they do not become origins of the selected record. When selection cannot be attributed, the
    whole input union is used only when it is a proven superset; otherwise the result is unknown.
    """

    def __init__(self, input_origins: dict[str, Any], inputs: dict[str, Any]):
        self.input_origins = input_origins
        self.inputs = inputs

    def _value(self, node: ast.AST) -> Any:
        return evaluate(ast.unparse(node), self.inputs)

    def shape(self, node: ast.AST) -> Any:
        if isinstance(node, ast.Expression):
            return self.shape(node.body)
        if isinstance(node, ast.Constant):
            return frozenset()
        if isinstance(node, ast.Name):
            return self.input_origins.get(node.id)
        if isinstance(node, (ast.List, ast.Tuple)):
            return [self.shape(child) for child in node.elts]
        if isinstance(node, ast.Dict):
            out: dict[str, Any] = {}
            for key, child in zip(node.keys, node.values):
                if not isinstance(key, ast.Constant):
                    return None
                out[str(key.value)] = self.shape(child)
            return out
        if isinstance(node, ast.IfExp):
            test_shape = self.shape(node.test)
            try:
                branch = node.body if self._value(node.test) else node.orelse
                branch_value = self._value(branch)
            except Exception:  # noqa: BLE001 - unknown branch: use the conservative union
                return _merge_origin_shapes([self.shape(node.body), self.shape(node.orelse)])
            if branch_value is None and _origin_shape_state(test_shape) == "G":
                return _merge_origin_shapes([test_shape])
            return self.shape(branch)
        if isinstance(node, ast.BoolOp):
            try:
                for index, value_node in enumerate(node.values):
                    truthy = bool(self._value(value_node))
                    last = index == len(node.values) - 1
                    if (last or (isinstance(node.op, ast.And) and not truthy)
                            or (isinstance(node.op, ast.Or) and truthy)):
                        return self.shape(value_node)
            except Exception:  # noqa: BLE001
                pass
            return _merge_origin_shapes([self.shape(value) for value in node.values])
        if isinstance(node, ast.Subscript):
            base = self.shape(node.value)
            try:
                index = self._value(node.slice)
            except Exception:  # noqa: BLE001
                return None
            if isinstance(index, bool) or not isinstance(index, (str, int, float)):
                return None
            if isinstance(base, dict):
                return base.get(str(index))
            if isinstance(base, list):
                if not isinstance(index, int) or isinstance(index, bool):
                    return None
                try:
                    return base[index]
                except IndexError:
                    return None
            return base if isinstance(base, (set, frozenset)) else None
        if isinstance(node, ast.Attribute):
            base = self.shape(node.value)
            if isinstance(base, dict):
                return base.get(node.attr)
            return base if isinstance(base, (set, frozenset)) else None
        if isinstance(node, ast.Call):
            return self._call_shape(node)
        if isinstance(node, ast.BinOp):
            left, right = self.shape(node.left), self.shape(node.right)
            try:
                left_value, right_value = self._value(node.left), self._value(node.right)
            except Exception:  # noqa: BLE001
                return _merge_origin_shapes([left, right])
            sequences = (list, tuple)
            if (isinstance(node.op, ast.Add) and isinstance(left_value, sequences)
                    and isinstance(right_value, sequences)):
                return _origin_elements(left, left_value) + _origin_elements(right, right_value)
            return _merge_origin_shapes([left, right])
        shapes = [self.shape(child) for child in ast.iter_child_nodes(node) if isinstance(child, ast.expr)]
        return _merge_origin_shapes(shapes)

    def _call_name(self, node: ast.Call) -> tuple[str, list[Any]]:
        if isinstance(node.func, ast.Name):
            return node.func.id, []
        if isinstance(node.func, ast.Attribute) and node.func.attr == "join":
            return "join", [self.shape(node.func.value)]
        return "", [self.shape(node.func)]

    def _call_shape(self, node: ast.Call) -> Any:
        name, func_inputs = self._call_name(node)
        args = list(node.args)
        if name in ("first", "last") and args:
            return self._index_selection_shape(node, name, args)
        if name in ("min", "max", "sorted") and args:
            return self._selection_shape(node, args)
        if name == "where" and args:
            return self._where_shape(node, args)
        if name == "pluck" and len(args) >= 2:
            return self._pluck_shape(node, args)
        if name == "get" and args:
            return self._get_shape(node, args)
        if name in ("any", "all") and args:
            return self._any_all_shape(node, args)
        if name == "zip":
            return self._zip_shape(node)
        if name == "enumerate" and args:
            return self._enumerate_shape(node, args)
        if name == "list" and args:
            shape = self.shape(args[0])
            try:
                value = self._value(args[0])
            except Exception:  # noqa: BLE001
                value = None
            if isinstance(shape, list) and isinstance(value, (list, tuple)) and len(shape) == len(value):
                return list(shape)
        shapes = [self.shape(arg) for arg in args]
        shapes.extend(self.shape(keyword.value) for keyword in node.keywords)
        shapes.extend(func_inputs)
        return _merge_origin_shapes(shapes)

    def _index_selection_shape(self, node: ast.Call, name: str, args: list[ast.expr]) -> Any:
        seq_shape = self.shape(args[0])
        try:
            seq_value = self._value(args[0])
            result = self._value(node)
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(seq_value, (list, tuple)):
            return None
        if seq_value:
            elements = _origin_elements(seq_shape, seq_value)
            index = 0 if name == "first" else len(seq_value) - 1
            return elements[index] if index < len(elements) else None
        if len(args) > 1:
            return self.shape(args[1])
        return frozenset() if result is None else None

    def _selection_shape(self, node: ast.Call, args: list[ast.expr]) -> Any:
        seq_shape = self.shape(args[0])
        try:
            seq_value = self._value(args[0])
            result = self._value(node)
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(seq_value, (list, tuple)):
            return None
        if isinstance(result, list):
            return [_matched_element_origin(seq_shape, seq_value, item) for item in result]
        return _matched_element_origin(seq_shape, seq_value, result)

    def _where_shape(self, node: ast.Call, args: list[ast.expr]) -> Any:
        seq_shape = self.shape(args[0])
        try:
            seq_value = self._value(args[0])
            result = self._value(node)
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(seq_value, (list, tuple)) or not isinstance(result, list):
            return None
        return [_matched_element_origin(seq_shape, seq_value, item) for item in result]

    def _pluck_shape(self, node: ast.Call, args: list[ast.expr]) -> Any:
        seq_shape = self.shape(args[0])
        try:
            seq_value = self._value(args[0])
            key_path = self._value(args[1])
            result = self._value(node)
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(seq_value, (list, tuple)) or not isinstance(result, list) or not isinstance(key_path, str):
            return None
        parts = key_path.split(".")
        elements = _origin_elements(seq_shape, seq_value)
        return [_origin_shape_at(element, parts) for element in elements]


    @staticmethod
    def _keyword_node(node: ast.Call, name: str) -> ast.expr | None:
        for keyword in node.keywords:
            if keyword.arg == name:
                return keyword.value
        return None

    def _get_shape(self, node: ast.Call, args: list[ast.expr]) -> Any:
        if len(args) < 2 or len(args) > 3:
            return None
        default_node = args[2] if len(args) > 2 else self._keyword_node(node, "default")
        if len(args) > 2 and self._keyword_node(node, "default") is not None:
            return None
        obj_shape = self.shape(args[0])
        try:
            obj_value = self._value(args[0])
            path = self._value(args[1])
            if obj_value is None:
                found = False
                parts = []
            else:
                _value, found = _path_value_or_default(obj_value, path, None)
                parts = _path_parts(obj_value, path) if found else []
            default_value = self._value(default_node) if default_node is not None else None
        except Exception:  # noqa: BLE001 - unknown path/existence: origin fails closed
            return None
        if found:
            return _origin_shape_at(obj_shape, parts)
        if default_value is None and _origin_shape_state(obj_shape) == "G":
            return _merge_origin_shapes([obj_shape])
        if default_node is None:
            return frozenset()
        return self.shape(default_node)

    def _any_all_shape(self, node: ast.Call, args: list[ast.expr]) -> Any:
        if len(args) != 1 or node.keywords:
            return None
        try:
            values = self._value(args[0])
            result = self._value(node)
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(values, (list, tuple)) or not isinstance(result, bool):
            return None
        elements = _origin_elements(self.shape(args[0]), values)
        if len(elements) != len(values):
            return None
        if not values:
            return frozenset()
        states = [_origin_shape_state(shape) for shape in elements]
        truthy = [bool(value) for value in values]
        name = node.func.id if isinstance(node.func, ast.Name) else ""
        witnesses = [index for index, yes in enumerate(truthy) if yes] if result else [
            index for index, yes in enumerate(truthy) if not yes]
        if (name == "any" and result) or (name == "all" and not result):
            grounded = [elements[index] for index in witnesses if states[index] == "G"]
            if grounded:
                return _merge_grounded_origins(grounded)
            return frozenset() if all(state == "C" for state in states) else None
        if all(state == "G" for state in states):
            return _merge_grounded_origins(elements)
        return frozenset() if all(state == "C" for state in states) else None

    def _zip_inputs(self, node: ast.Call) -> list[tuple[Any, Any]] | None:
        inputs: list[tuple[Any, Any]] = []
        for arg in node.args:
            if isinstance(arg, ast.Starred):
                try:
                    expanded = self._value(arg.value)
                except Exception:  # noqa: BLE001
                    return None
                if not isinstance(expanded, (list, tuple)):
                    return None
                shape = self.shape(arg.value)
                shapes = _origin_elements(shape, expanded)
                if len(shapes) != len(expanded):
                    return None
                for value, item_shape in zip(expanded, shapes):
                    inputs.append((value, item_shape))
            else:
                try:
                    value = self._value(arg)
                except Exception:  # noqa: BLE001
                    return None
                inputs.append((value, self.shape(arg)))
        return inputs

    def _zip_shape(self, node: ast.Call) -> Any:
        inputs = self._zip_inputs(node)
        if inputs is None:
            return None
        if not inputs:
            return []
        sequences = []
        for value, shape in inputs:
            if not isinstance(value, (list, tuple)):
                return None
            sequences.append((value, _origin_elements(shape, value)))
        width = min(len(value) for value, _shapes in sequences)
        if len(sequences) * width > MAX_TOTAL_CELLS:
            return None
        out = []
        for index in range(width):
            row = []
            for value, shapes in sequences:
                row.append(shapes[index] if index < len(shapes) else None)
            out.append(row)
        return out

    def _enumerate_shape(self, node: ast.Call, args: list[ast.expr]) -> Any:
        if not args:
            return None
        start_node = args[1] if len(args) > 1 else self._keyword_node(node, "start")
        if len(args) > 1 and self._keyword_node(node, "start") is not None:
            return None
        try:
            values = self._value(args[0])
            if start_node is not None:
                self._value(start_node)
            result = self._value(node)
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(values, (list, tuple)) or not isinstance(result, list):
            return None
        index_shape = self.shape(start_node) if start_node is not None else frozenset()
        elements = _origin_elements(self.shape(args[0]), values)
        if len(elements) != len(result) or len(result) * 2 > MAX_TOTAL_CELLS:
            return None
        out = []
        for element in elements:
            out.append([index_shape, element])
        return out


# Helpers whose result is one (or a reordering) of their input elements, and helpers whose result
# aggregates or converts their first (data) argument. Other arguments are parameters (key, default,
# ndigits, path, comparison value) and may be planner constants, but never ungrounded values.
_SELECTOR_HELPERS = {"first", "min", "max", "sorted"}
_AGGREGATE_HELPERS = {"sum", "len", "round", "abs", "int", "float", "str", "bool", "list", "join", "pluck", "where"}
_TRANSFORM_HELPERS = {"lower", "upper", "strip", "split", "any", "all", "date_iso", "date_diff_days"}

# Comparative language is domain-independent ordering evidence.  Output keys such as max_tablet do
# not match these word-boundary patterns because '_' is a word character.  Bare more/most/less/least
# are deliberately absent from the generic patterns: their object determines the metric, so they are
# resolved separately and unresolved uses fail closed.
_MAX_ORDER_RE = re.compile(
    r"\b(?:max|maximum|maximal|greatest|highest|largest|biggest|higher|greater|larger|"
    r"bigger|longer|longest)\b",
    re.I,
)
_MIN_ORDER_RE = re.compile(
    r"\b(?:min|minimum|minimal|lowest|smallest|fewest|lower|smaller|fewer|shorter|shortest)\b",
    re.I,
)
_MODIFIER_RE = r"(?:(more|most|less|least)\s+)?"
_COST_MIN_ORDER_RE = re.compile(
    r"\b" + _MODIFIER_RE +
    r"(?:affordable|cheap|cheaper|cheapest|inexpensive|low(?:er|est)?(?:\s+|-)cost|"
    r"low(?:\s+|-)priced|budget(?:\s+|-)friendly)\b",
    re.I,
)
_COST_MAX_ORDER_RE = re.compile(
    r"\b" + _MODIFIER_RE +
    r"(?:expensive|costly|costlier|costliest|pricey|pricier|priciest|"
    r"high(?:er|est)?(?:\s+|-)cost|high(?:\s+|-)priced)\b",
    re.I,
)
_TIME_MIN_ORDER_RE = re.compile(
    r"\b" + _MODIFIER_RE + r"(?:earlier|earliest|older|oldest|first|sooner|soonest)\b",
    re.I,
)
_TIME_MAX_ORDER_RE = re.compile(
    r"\b" + _MODIFIER_RE + r"(?:later|latest|newer|newest|last)\b",
    re.I,
)
_UNRESOLVED_ORDER_RE = re.compile(
    r"\b(?:better|best|worse|worst|preferable|preferred|superior|inferior)\b",
    re.I,
)
_MORE_ORDER_RE = re.compile(r"\b(?:more|most|less|least)\b", re.I)


class _ProvenanceEvaluator:
    """Conservative abstract interpretation of a compute expression over input provenance."""

    def __init__(self, names: dict[str, str], inputs: dict[str, Any], goal_text: str = "",
                 input_origins: dict[str, Any] | None = None,
                 label_binding: Any = None, origin_canonicalizer: Any = None):
        self.names = names
        self.inputs = inputs
        self.goal_text = goal_text or ""
        self.input_origins = input_origins or {}
        self.label_binding = label_binding
        self.origin_canonicalizer = origin_canonicalizer

    def _value(self, node: ast.AST) -> Any:
        return evaluate(ast.unparse(node), self.inputs)

    def shape(self, node: ast.AST) -> Any:
        if isinstance(node, ast.Expression):
            return self.shape(node.body)
        if isinstance(node, ast.Constant):
            if (isinstance(node.value, str) and node.value.strip() and
                    re.search(r"(?<!\w)" + re.escape(node.value) + r"(?!\w)", self.goal_text)):
                return "L"
            return "C"
        if isinstance(node, ast.Name):
            return self.names.get(node.id, "U")
        if isinstance(node, (ast.List, ast.Tuple)):
            return [self.shape(e) for e in node.elts]
        if isinstance(node, ast.Dict):
            out: dict[str, Any] = {}
            for key, value in zip(node.keys, node.values):
                if not isinstance(key, ast.Constant):
                    return "U"
                out[str(key.value)] = self.shape(value)
            return out
        if isinstance(node, ast.IfExp):
            test_shape = self.shape(node.test)
            try:
                branch = node.body if self._value(node.test) else node.orelse
                branch_value = self._value(branch)
            except Exception:  # noqa: BLE001 - unknown branch: grounded only if both branches are
                body = self._label_selection_shape(node, node.body, test_shape)
                orelse = self._label_selection_shape(node, node.orelse, test_shape)
                return "G" if _shape_grounded(body) and _shape_grounded(orelse) else "U"
            if branch_value is None and _shape_grounded(test_shape):
                return _derive([test_shape])
            return self._label_selection_shape(node, branch, test_shape)
        if isinstance(node, ast.BoolOp):
            try:
                for i, value_node in enumerate(node.values):
                    truthy = bool(self._value(value_node))
                    last = i == len(node.values) - 1
                    if (last or (isinstance(node.op, ast.And) and not truthy)
                            or (isinstance(node.op, ast.Or) and truthy)):
                        return self.shape(value_node)
            except Exception:  # noqa: BLE001 - unknown operand: grounded only if all operands are
                pass
            shapes = [self.shape(v) for v in node.values]
            return "G" if all(_shape_grounded(s) for s in shapes) else "U"
        if isinstance(node, ast.Subscript):
            base = self.shape(node.value)
            index_node = node.slice
            constant_index = isinstance(index_node, ast.Constant) and isinstance(index_node.value, (str, int))
            index_shape = "C" if constant_index else self.shape(index_node)
            if isinstance(base, (dict, list)):
                try:
                    index = self._value(index_node)
                except Exception:  # noqa: BLE001
                    index = None
                if isinstance(base, dict) and isinstance(index, (str, int, float, bool)):
                    return base.get(str(index), "U")
                if isinstance(base, list) and isinstance(index, int) and not isinstance(index, bool):
                    try:
                        return base[index]
                    except IndexError:
                        return "U"
                return "G" if _shape_grounded(base) and _derive([index_shape]) != "U" else "U"
            # A constant dict/list key is addressing syntax, not answer evidence; the selected
            # element carries its container's provenance.
            return "U" if _derive([index_shape]) == "U" else base
        if isinstance(node, ast.Attribute):
            base = self.shape(node.value)
            if isinstance(base, dict):
                return base.get(node.attr, "U")
            if isinstance(base, list):
                return "U"
            return base
        if isinstance(node, ast.Call):
            return self._call_shape(node)
        if isinstance(node, ast.BinOp):
            return self._binop_shape(node)
        children: list[Any] = []
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.expr):
                children.append(self.shape(child))
        return _derive(children)

    def _label_selection_shape(self, if_node: ast.IfExp, branch: ast.AST, test_shape: Any) -> Any:
        """A goal label is evidence only for a valid candidate choice and comparison."""
        shape = self.shape(branch)
        if not _shape_has_goal_label(shape):
            return shape
        ok = self._valid_goal_label_if(if_node) and _shape_grounded(test_shape)
        return _shape_replace_goal_labels(shape, "G" if ok else "U")

    @staticmethod
    def _whole_label_matches(label: str, text: str) -> list[re.Match[str]]:
        return list(re.finditer(r"(?<!\w)" + re.escape(label) + r"(?!\w)", text))

    def _label_has_standalone_goal_occurrence(self, label: str) -> bool:
        """Whether ``label`` occurs as its own contestant phrase, not only inside a longer one.

        Word-boundary matching alone cannot distinguish candidate ``Alpha`` from the longer candidate
        ``Alpha Prime``.  An occurrence adjacent to a capitalized/numeric non-function word is part of
        that longer phrase.  A separate unembedded occurrence is still valid, which is what makes a
        genuine ``Tea`` / ``Black Tea`` comparison legitimate.
        """
        stopwords = {
            "a", "an", "and", "are", "as", "between", "both", "by", "choose", "compare",
            "determine", "each", "find", "for", "from", "in", "inspect", "is", "of", "on",
            "open", "or", "pick", "select", "the", "then", "to", "which", "with",
        }
        exact_quote_spans: list[tuple[int, int]] = []
        for quoted in re.finditer(r"(['\"])(.*?)\1", self.goal_text, flags=re.S):
            inner = quoted.group(2)
            if " ".join(inner.split()) == label:
                exact_quote_spans.append((quoted.start(2), quoted.end(2)))
        for match in self._whole_label_matches(label, self.goal_text):
            if any(start <= match.start() and match.end() <= end for start, end in exact_quote_spans):
                return True
            before = self.goal_text[:match.start()]
            after = self.goal_text[match.end():]
            embedded = False
            previous = re.search(r"([A-Z0-9][\w-]*)\s$", before)
            if previous and previous.group(1).casefold() not in stopwords:
                embedded = True
            following = re.match(r"\s+([A-Z0-9][\w-]*)(?:\W|$)", after)
            if following and following.group(1).casefold() not in stopwords:
                embedded = True
            if not embedded:
                return True
        return False

    def _valid_goal_label_if(self, node: ast.IfExp) -> bool:
        branches = [node.body, node.orelse]
        labels: list[str] = []
        for branch in branches:
            if not isinstance(branch, ast.Constant) or not isinstance(branch.value, str) or not branch.value.strip():
                return False
            labels.append(branch.value.strip())
        if len(set(labels)) != len(labels):
            return False
        for label in labels:
            # Labels must occur as whole phrases with the same spelling/case as the goal.  Binding to
            # the compared records below is what excludes partial candidates such as "Tea" for "Black Tea"
            # when "Tea" itself is not a contestant, while still permitting a legitimate Tea/Black Tea pair.
            if not self._label_has_standalone_goal_occurrence(label):
                return False
        return self._valid_label_comparison(node.test, labels)

    def _source_paths(self, node: ast.AST) -> set[str] | None:
        """Flatten canonical value-aware per-path origins of one expression."""
        shape = _OriginEvaluator(self.input_origins, self.inputs).shape(node)
        paths = _flatten_origin_shape(shape)
        if paths is None or self.origin_canonicalizer is None:
            return paths
        return {self.origin_canonicalizer(path) for path in paths}

    @staticmethod
    def _paths_overlap(left: set[str], right: set[str]) -> bool:
        for a in left:
            for b in right:
                if a == b or a.startswith(b + ".") or b.startswith(a + "."):
                    return True
        return False

    def _operand_binds_label(self, operand: ast.AST, label: str, peer_operand: ast.AST | None = None,
                             contestant_labels: frozenset[str] | None = None) -> bool:
        if self.label_binding is None:
            return False
        paths = self._source_paths(operand)
        if paths is None or not paths:
            return False
        peer_paths = self._source_paths(peer_operand) if peer_operand is not None else None
        if peer_operand is not None and (peer_paths is None or not peer_paths):
            return False
        try:
            return bool(self.label_binding(
                frozenset(paths), label,
                frozenset(peer_paths) if peer_paths is not None else None,
                contestant_labels,
            ))
        except Exception:  # noqa: BLE001 - label evidence fails closed
            return False

    @staticmethod
    def _flip_direction(direction: str) -> str:
        return "min" if direction == "max" else "max"

    def _requested_order_direction(self) -> str | None:
        """The extremum requested by the goal, or ``unresolved`` for an unknown comparison.

        Inverse-cost and temporal words carry their own polarity (``more affordable`` is a minimum,
        while ``more expensive`` is a maximum).  Other ``more``/``less`` phrases select a maximum or
        minimum of their stated metric.  Judgment words such as ``better`` do not state which metric
        or ordering to use, so label evidence fails closed rather than guessing.
        """
        goal = self.goal_text.casefold()
        directions: set[str] = set()
        explicit = False
        unresolved = False
        masked = goal

        def blank(match: re.Match[str]) -> None:
            nonlocal masked
            masked = masked[:match.start()] + " " * (match.end() - match.start()) + masked[match.end():]

        def add_specific(pattern: re.Pattern[str], base_direction: str) -> None:
            nonlocal explicit
            for match in pattern.finditer(goal):
                explicit = True
                direction = base_direction
                modifier = (match.group(1) or "").casefold()
                if modifier in {"less", "least"}:
                    direction = self._flip_direction(direction)
                directions.add(direction)
                blank(match)

        # Specific inverse/direct meanings win over the bare modifier: "more affordable" means the
        # minimum price, while "more expensive" means the maximum.
        add_specific(_COST_MIN_ORDER_RE, "min")
        add_specific(_COST_MAX_ORDER_RE, "max")
        add_specific(_TIME_MIN_ORDER_RE, "min")
        add_specific(_TIME_MAX_ORDER_RE, "max")

        if _UNRESOLVED_ORDER_RE.search(masked):
            explicit = True
            unresolved = True

        for pattern, direction in ((_MAX_ORDER_RE, "max"), (_MIN_ORDER_RE, "min")):
            for match in pattern.finditer(masked):
                explicit = True
                directions.add(direction)
                blank(match)

        for match in _MORE_ORDER_RE.finditer(masked):
            explicit = True
            directions.add("max" if match.group(0).casefold() in {"more", "most"} else "min")
            blank(match)

        if unresolved or len(directions) > 1:
            return "unresolved" if explicit else None
        if len(directions) == 1:
            return next(iter(directions))
        return None

    def _valid_label_comparison(self, node: ast.AST, labels: list[str]) -> bool:
        if not isinstance(node, ast.Compare) or len(node.ops) != 1 or len(node.comparators) != 1:
            return False
        if not isinstance(node.ops[0], (ast.Lt, ast.LtE, ast.Gt, ast.GtE)):
            return False
        left_node = node.left
        right_node = node.comparators[0]
        try:
            if ast.unparse(left_node) == ast.unparse(right_node):
                return False
            left_value = self._value(left_node)
            right_value = self._value(right_node)
        except Exception:  # noqa: BLE001
            return False
        # Equality does not select a winner for either branch, even under <=/>=.
        try:
            if left_value == right_value:
                return False
        except Exception:  # noqa: BLE001
            return False
        left_shape = self.shape(left_node)
        right_shape = self.shape(right_node)
        if not (_shape_grounded(left_shape) and _shape_grounded(right_shape)):
            return False
        left_paths = self._source_paths(left_node)
        right_paths = self._source_paths(right_node)
        if left_paths is None or right_paths is None or not left_paths or not right_paths:
            return False
        if self._paths_overlap(left_paths, right_paths):
            return False
        # Branch position alone does not identify the winner.  When the goal asks for a maximum,
        # ``"B" if a < b else "A"`` selects the right operand in the true branch; when it asks for
        # a minimum, the same operator selects the left operand directly.  If the goal states no
        # extremum, retain the conservative direct reading used for neutral "which wins" comparisons.
        direction = self._requested_order_direction()
        if direction == "unresolved":
            return False
        less_than = isinstance(node.ops[0], (ast.Lt, ast.LtE))
        inverted = ((direction == "max" and less_than)
                    or (direction == "min" and not less_than))
        body_operand = right_node if inverted else left_node
        orelse_operand = left_node if inverted else right_node
        contestants = frozenset(labels)
        return (self._operand_binds_label(body_operand, labels[0], orelse_operand, contestants)
                and self._operand_binds_label(orelse_operand, labels[1], body_operand, contestants))

    def _binop_shape(self, node: ast.BinOp) -> Any:
        """Arithmetic derives; sequence concatenation keeps each element's own provenance.

        ``grounded_rows + [literal]`` is a list whose last element is a planner constant, so a later
        selection that lands on it is not grounded. Any other sequence operator (repetition, or an
        operand whose value cannot be evaluated) is grounded only when every element is.
        """
        left, right = self.shape(node.left), self.shape(node.right)
        try:
            left_value, right_value = self._value(node.left), self._value(node.right)
        except Exception:  # noqa: BLE001 - unknown operand values: fail closed for any container
            return _all_of([left, right])
        sequences = (list, tuple)
        if not isinstance(left_value, sequences) and not isinstance(right_value, sequences):
            return _derive([left, right])
        if isinstance(node.op, ast.Add) and isinstance(left_value, sequences) and isinstance(right_value, sequences):
            return _element_shapes(left, left_value) + _element_shapes(right, right_value)
        return _all_of([left, right])

    def _parameter_shape(self, node: ast.AST) -> Any:
        shape = self.shape(node)
        return "C" if shape == "L" else shape

    def _call_shape(self, node: ast.Call) -> Any:
        """Per-helper provenance: a selection is its selected element's; an aggregate needs grounded data."""
        if isinstance(node.func, ast.Name):
            name = node.func.id
            func_inputs: list[Any] = []
        elif isinstance(node.func, ast.Attribute) and node.func.attr == "join":
            name = "join"  # "sep".join(values): the separator is a parameter
            func_inputs = [self.shape(node.func.value)]
        else:
            name = ""
            func_inputs = [self.shape(node.func)]
        args = list(node.args)
        keyword_nodes = [(kw.arg, kw.value) for kw in node.keywords]
        keywords = [value for _name, value in keyword_nodes]
        if name == "get" and args:
            return self._get_shape(node, args)
        if name in ("any", "all") and args:
            return self._any_all_shape(node, args)
        if name == "zip":
            return self._zip_shape(node)
        if name == "enumerate" and args:
            return self._enumerate_shape(node, args)
        if name in _TRANSFORM_HELPERS and args:
            return self._transform_shape(node, name, args, keywords, func_inputs)
        if name in _SELECTOR_HELPERS and args:
            # first(values, default): the default is a candidate result, not a parameter.
            n_candidates = 2 if name == "first" else 1
            params = [self._parameter_shape(a) for a in args[n_candidates:] + keywords] + func_inputs
            if any(_derive([p]) == "U" for p in params):
                return "U"
            return self._selection_shape(node, name, args[:n_candidates])
        if name in _AGGREGATE_HELPERS and args:
            if name == "sum":
                return self._sum_shape(args, keyword_nodes, func_inputs)
            params = [self._parameter_shape(a) for a in args[1:] + keywords] + func_inputs
            if any(_derive([p]) == "U" for p in params):
                return "U"
            return _all_of([self.shape(args[0])])
        # Unknown helper (or no arguments): grounded only if every input is.
        return _all_of([self.shape(a) for a in args + keywords] + func_inputs)

    @staticmethod
    def _keyword_node(node: ast.Call, name: str) -> ast.expr | None:
        for keyword in node.keywords:
            if keyword.arg == name:
                return keyword.value
        return None

    def _get_shape(self, node: ast.Call, args: list[ast.expr]) -> Any:
        if len(args) < 2 or len(args) > 3:
            return "U"
        if _derive([self._parameter_shape(args[1])]) == "U":
            return "U"
        default_node = args[2] if len(args) > 2 else self._keyword_node(node, "default")
        if len(args) > 2 and self._keyword_node(node, "default") is not None:
            return "U"
        obj_shape = self.shape(args[0])
        try:
            obj_value = self._value(args[0])
            path = self._value(args[1])
            if obj_value is None:
                found = False
                parts = []
            else:
                _value, found = _path_value_or_default(obj_value, path, None)
                parts = _path_parts(obj_value, path) if found else []
            default_value = self._value(default_node) if default_node is not None else None
        except Exception:  # noqa: BLE001 - unknown path/existence: provenance fails closed
            return "U"
        if found:
            return _shape_at(obj_shape, parts)
        if default_value is None and _shape_grounded(obj_shape):
            return _derive([obj_shape])
        if default_node is None:
            return "C"
        return self.shape(default_node)

    def _any_all_shape(self, node: ast.Call, args: list[ast.expr]) -> Any:
        if len(args) != 1 or node.keywords:
            return "U"
        try:
            values = self._value(args[0])
            result = self._value(node)
        except Exception:  # noqa: BLE001
            return "U"
        if not isinstance(values, (list, tuple)) or not isinstance(result, bool):
            return "U"
        elements = _element_shapes(self.shape(args[0]), values)
        if len(elements) != len(values):
            return "U"
        if not values:
            return "C"
        states = [_shape_leaf_state(shape) for shape in elements]
        truthy = [bool(value) for value in values]
        name = node.func.id if isinstance(node.func, ast.Name) else ""
        witnesses = [index for index, yes in enumerate(truthy) if yes] if result else [
            index for index, yes in enumerate(truthy) if not yes]
        if (name == "any" and result) or (name == "all" and not result):
            if any(states[index] == "G" for index in witnesses):
                return "G"
            return "C" if all(state == "C" for state in states) else "U"
        if all(state == "G" for state in states):
            return "G"
        return "C" if all(state == "C" for state in states) else "U"

    def _zip_inputs(self, node: ast.Call) -> list[tuple[Any, Any]] | None:
        inputs: list[tuple[Any, Any]] = []
        for arg in node.args:
            if isinstance(arg, ast.Starred):
                try:
                    expanded = self._value(arg.value)
                except Exception:  # noqa: BLE001
                    return None
                if not isinstance(expanded, (list, tuple)):
                    return None
                shape = self.shape(arg.value)
                shapes = _element_shapes(shape, expanded) if isinstance(expanded, (list, tuple)) else []
                if len(shapes) != len(expanded):
                    return None
                for value, item_shape in zip(expanded, shapes):
                    inputs.append((value, item_shape))
            else:
                try:
                    value = self._value(arg)
                except Exception:  # noqa: BLE001
                    return None
                inputs.append((value, self.shape(arg)))
        return inputs

    def _zip_shape(self, node: ast.Call) -> Any:
        inputs = self._zip_inputs(node)
        if inputs is None:
            return "U"
        if not inputs:
            return []
        sequences = []
        for value, shape in inputs:
            if not isinstance(value, (list, tuple)):
                return "U"
            sequences.append((value, _element_shapes(shape, value)))
        width = min(len(value) for value, _shapes in sequences)
        if len(sequences) * width > MAX_TOTAL_CELLS:
            return "U"
        out = []
        for index in range(width):
            row = []
            for value, shapes in sequences:
                row.append(shapes[index] if index < len(shapes) else "U")
            out.append(row)
        return out

    def _enumerate_shape(self, node: ast.Call, args: list[ast.expr]) -> Any:
        if not args:
            return "U"
        start_node = args[1] if len(args) > 1 else self._keyword_node(node, "start")
        if len(args) > 1 and self._keyword_node(node, "start") is not None:
            return "U"
        start_shape = self._parameter_shape(start_node) if start_node is not None else "C"
        if _derive([start_shape]) == "U":
            return "U"
        try:
            values = self._value(args[0])
            result = self._value(node)
        except Exception:  # noqa: BLE001
            return "U"
        if not isinstance(values, (list, tuple)) or not isinstance(result, list):
            return "U"
        elements = _element_shapes(self.shape(args[0]), values)
        if len(elements) != len(result) or len(result) * 2 > MAX_TOTAL_CELLS:
            return "U"
        index_shape = _derive([start_shape])
        out = []
        for element in elements:
            out.append([index_shape, element])
        return out

    def _transform_shape(self, node: ast.Call, name: str, args: list[ast.expr],
                         keywords: list[ast.expr], func_inputs: list[Any]) -> Any:
        data_count = 2 if name == "date_diff_days" else 1
        if len(args) < data_count:
            return "U"
        params = [self._parameter_shape(a) for a in args[data_count:] + keywords] + func_inputs
        if any(_derive([p]) == "U" for p in params):
            return "U"
        data_shape = _derive([self.shape(a) for a in args[:data_count]])
        if name != "split":
            return data_shape
        try:
            result = self._value(node)
        except Exception:  # noqa: BLE001
            return "U"
        if not isinstance(result, list):
            return "U"
        return [data_shape] * len(result)

    def _sum_shape(self, args: list[ast.expr], keyword_nodes: list[tuple[str | None, ast.expr]],
                   func_inputs: list[Any]) -> Any:
        """Provenance of sum(values, start=0, key=...).

        A zero start is the additive identity: it is a parameter and does not contribute provenance.
        A non-zero start is itself an addend wherever it appears, so it must be grounded just like every
        element.  On a verified-empty collection a zero start therefore stays grounded (the zero records
        the verified emptiness); on a planner-literal empty list it is only constant, never page evidence.
        """
        data_shape = self.shape(args[0])
        start_node = args[1] if len(args) > 1 else None
        parameter_nodes = list(args[2:] if len(args) > 1 else args[1:])
        for keyword, value in keyword_nodes:
            if keyword == "start":
                if start_node is not None:
                    return "U"  # duplicate start: evaluation will fail, so provenance fails closed
                start_node = value
            else:
                parameter_nodes.append(value)
        params = [self._parameter_shape(a) for a in parameter_nodes] + func_inputs
        if any(_derive([p]) == "U" for p in params):
            return "U"
        contributors = [data_shape]
        if start_node is not None:
            start_shape = self.shape(start_node)
            try:
                start_value = self._value(start_node)
                nonzero = bool(start_value != 0)
            except Exception:  # noqa: BLE001 - cannot prove identity: treat the initializer as contributing
                nonzero = True
            if nonzero:
                contributors.append(start_shape)
        return _all_of(contributors)

    def _selection_key_path(self, node: ast.Call, name: str) -> str | None:
        key_node = node.args[1] if name in ("min", "max", "sorted") and len(node.args) > 1 else None
        for keyword in node.keywords:
            if keyword.arg == "key":
                key_node = keyword.value
        if key_node is None:
            return None
        try:
            value = self._value(key_node)
        except Exception:  # noqa: BLE001
            return None
        return value if isinstance(value, str) and value else None

    def _selection_shape(self, node: ast.Call, name: str, candidate_nodes: list[ast.expr]) -> Any:
        seq_shape = self.shape(candidate_nodes[0])
        default_shape = self.shape(candidate_nodes[1]) if len(candidate_nodes) > 1 else "C"
        try:
            seq_value = self._value(candidate_nodes[0])
            result = self._value(node)
        except Exception:  # noqa: BLE001 - selection not attributable: every candidate must be grounded
            return _all_of([seq_shape, default_shape] if name == "first" else [seq_shape])
        if not isinstance(seq_shape, list):
            if name == "first" and not seq_value:
                return default_shape
            return _all_of([seq_shape])
        if not isinstance(seq_value, (list, tuple)) or len(seq_value) != len(seq_shape):
            return _all_of([seq_shape, default_shape] if name == "first" else [seq_shape])

        key_path = self._selection_key_path(node, name)
        key_parts = key_path.split(".") if key_path else []

        def key_grounded(item_shape: Any) -> bool:
            return bool(key_parts) and _shape_grounded(_shape_at(item_shape, key_parts))

        # A winning label is comparison provenance only when every candidate's comparison key
        # is grounded; otherwise an unmeasured candidate could have won.
        all_keys_grounded = bool(key_parts) and all(key_grounded(item_shape) for item_shape in seq_shape)

        def candidate_shape(index: int) -> Any:
            shape = seq_shape[index]
            if all_keys_grounded and key_grounded(shape):
                return _shape_replace_goal_labels(shape, "G")
            return shape

        def attribute(item: Any) -> Any:
            matches = [candidate_shape(i) for i, value in enumerate(seq_value) if _same_value(value, item)]
            if len(matches) == 1:
                return matches[0]
            return _all_of(matches) if matches else "U"

        if name == "first":
            return seq_shape[0] if seq_value else default_shape
        if name == "sorted":
            return [attribute(item) for item in result] if isinstance(result, list) else "U"
        return attribute(result)


def _element_shapes(shape: Any, value: list | tuple) -> list[Any]:
    """Per-element provenance of a sequence value; a whole-sequence leaf covers each element."""
    if isinstance(shape, list) and len(shape) == len(value):
        return list(shape)
    if isinstance(shape, list):
        return [_all_of([shape])] * len(value)
    if isinstance(shape, dict):
        return ["U"] * len(value)
    return [shape] * len(value)


def _same_value(a: Any, b: Any) -> bool:
    try:
        return type(a) is type(b) and a == b
    except Exception:  # noqa: BLE001
        return False


def _shape_at(shape: Any, path: list[str]) -> Any:
    cur = shape
    for part in path:
        if isinstance(cur, dict):
            if part not in cur:
                return "U"
            cur = cur[part]
        elif isinstance(cur, list):
            if not part.isdigit() or int(part) >= len(cur):
                return "U"
            cur = cur[int(part)]
        else:
            return cur  # a leaf's provenance covers every sub-path of its value
    return cur


def _expression_input_names(expression: str) -> set[str]:
    """Names used as data inputs in a compute expression, excluding direct allowlisted function calls."""

    class Visitor(ast.NodeVisitor):
        def __init__(self) -> None:
            self.names: set[str] = set()

        def visit_Name(self, node: ast.Name) -> None:  # noqa: N802 - ast visitor API
            self.names.add(node.id)

        def visit_Call(self, node: ast.Call) -> None:  # noqa: N802 - ast visitor API
            # The function position is the allowlisted function itself, not a data input.
            for arg in node.args:
                self.visit(arg)
            for keyword in node.keywords:
                self.visit(keyword.value)

    try:
        tree = ast.parse(expression or "", mode="eval")
    except SyntaxError:
        return set()
    visitor = Visitor()
    visitor.visit(tree)
    return visitor.names - _COMPUTE_INPUT_FUNCTIONS


class _NoneMissingGetRewrite(ast.NodeTransformer):
    def visit_Call(self, node: ast.Call) -> ast.AST:  # noqa: N802 - ast visitor API
        self.generic_visit(node)
        if not isinstance(node.func, ast.Name) or node.func.id != "get" or not 2 <= len(node.args) <= 3:
            return node
        default_node = node.args[2] if len(node.args) > 2 else None
        if default_node is None:
            for keyword in node.keywords:
                if keyword.arg == "default":
                    default_node = keyword.value
                    break
        if default_node is None:
            default_node = ast.Constant(value=None)
        rewritten = ast.IfExp(
            body=copy.deepcopy(default_node),
            test=ast.Compare(
                left=copy.deepcopy(node.args[0]),
                ops=[ast.Eq()],
                comparators=[ast.Constant(value=None)],
            ),
            orelse=node,
        )
        return ast.copy_location(rewritten, node)


def _evaluate_compute(expression: str, inputs: dict[str, Any]) -> Any:
    try:
        return evaluate(expression, inputs)
    except ComputeError as error:
        message = str(error)
        if "function get failed: cannot access key" not in message or "NoneType" not in message:
            raise
        tree = ast.parse(expression or "", mode="eval")
        rewritten = ast.fix_missing_locations(_NoneMissingGetRewrite().visit(tree))
        rewritten_expression = ast.unparse(rewritten)
        if rewritten_expression == expression:
            raise
        return evaluate(rewritten_expression, inputs)


def _response_parts(response: Any) -> tuple[str, Any, dict[str, Any]]:
    """Accept either the provider LLMResponse or a lightweight fake/dict in tests."""
    if isinstance(response, dict):
        text = response.get("text") or ""
        obj = response.get("json")
        meta = {k: response.get(k) for k in ("provider", "billing_mode", "model", "latency_s", "usd", "tokens",
                                             "attempts", "usd_held", "first_attempt_unaudited")
                if k in response}
    else:
        text = getattr(response, "text", "") or ""
        obj = getattr(response, "json", None)
        keys = ("provider", "billing_mode", "model", "latency_s", "usd", "tokens", "requested_model", "fallback_from",
                "attempts", "usd_held", "first_attempt_unaudited")
        meta = {k: getattr(response, k) for k in keys if hasattr(response, k)}
    if obj is None:
        obj = llm.parse_json(text)
    return text, obj, meta


_COMMIT_NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}
_COMMIT_OBJECT_RE = re.compile(
    r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten)?\s*"
    r"(messages|message|emails|email|invites|invitations?|posts?|comments?|orders?|payments?|bookings?|users?|items?)\b",
    re.IGNORECASE,
)


def implied_external_commit_count(text: str | None) -> int:
    """Conservative lower bound for irreversible operations implied by one leaf task."""
    value = str(text or "").casefold()
    if not value.strip():
        return 1
    implied = 1
    plural_nouns = {"messages", "emails", "invites", "invitations", "posts", "comments", "orders", "payments", "bookings", "users", "items"}
    for match in _COMMIT_OBJECT_RE.finditer(value):
        raw_number, noun = match.groups()
        count = int(raw_number) if raw_number and raw_number.isdigit() else _COMMIT_NUMBER_WORDS.get(raw_number or "", 0)
        if not count and noun.casefold() in plural_nouns:
            count = 2
        implied = max(implied, count or 1)
    if re.search(r"\b(?:each|every|all)\b", value):
        explicit = [int(n) for n in re.findall(r"\b(\d+)\b", value)]
        implied = max(implied, max(explicit) if explicit else 2)
    return max(1, implied)


def observed_external_operations(receipt: dict[str, Any]) -> int:
    """Count observed external operations in a public receipt."""
    count = 0
    for effect in receipt.get("side_effects") or []:
        if not isinstance(effect, dict):
            continue
        kind = str(effect.get("kind") or "").casefold()
        if kind == "http_write" or "commit" in kind or kind in {"external_operation", "write"}:
            count += 1
    for request in receipt.get("commit_requests") or []:
        if isinstance(request, dict) or request:
            count += 1
    errors = " ".join(str(x) for x in receipt.get("errors") or [])
    if "COMMIT_BLOCKED" in errors and count == 0:
        count = 1
    if count == 0 and receipt.get("effect_class") == "external_commit" and receipt.get("status") == "ok":
        count = 1
    return count


def _canonical_receipt_site_key(value: Any) -> str:
    """Canonical auth-qualified Atlas key carried by a leaf receipt (empty when absent/invalid)."""
    if not isinstance(value, str) or not value.strip():
        return ""
    bare, state = auth.split(value.strip())
    try:
        bare = canonical_site(bare)
        state = canonical_auth_state(state)
    except ValueError:
        return value.strip().lower()
    return auth.keyed(bare, state)


def normalize_receipt(value: Any, spec: StepSpec) -> ExecutionReceipt:
    if isinstance(value, ExecutionReceipt):
        receipt = value
    elif isinstance(value, dict):
        receipt = ExecutionReceipt.from_dict(value)
    else:
        raise TypeError(f"solve_step returned {type(value).__name__}, expected ExecutionReceipt or dict")
    # An adapter receipt must belong to the exact action that was dispatched: task id, auth-qualified
    # site key, contract kind/effect and session. A mismatched one is failed; otherwise a leaf adapter
    # could attach another step's verified evidence to this spec.
    mismatches: list[str] = []
    if receipt.task_id != spec.id:
        mismatches.append(f"task_id {receipt.task_id!r} != {spec.id!r}")
    expected_site = auth.keyed(spec.site or "", spec.auth_state)
    got_site = _canonical_receipt_site_key(receipt.site)
    if got_site != expected_site:
        mismatches.append(f"site/auth key {receipt.site!r} != {expected_site!r}")
    if receipt.task_kind != spec.task_kind:
        mismatches.append(f"task_kind {receipt.task_kind!r} != {spec.task_kind!r}")
    if receipt.effect_class != spec.effect_class:
        mismatches.append(f"effect_class {receipt.effect_class!r} != {spec.effect_class!r}")
    if (receipt.session_id or None) != (spec.session_id or None):
        mismatches.append(f"session_id {receipt.session_id!r} != {spec.session_id!r}")
    if mismatches:
        errors = list(receipt.errors or [])
        mismatch = "receipt does not match dispatched action: " + "; ".join(mismatches)
        if mismatch not in errors:
            errors.insert(0, mismatch)
        receipt = dataclass_replace(receipt, status="failed", verified=False, output=None, output_type="none", errors=errors)
    # An incomplete request audit cannot show the step stayed within its effect class. The receipt is
    # failed and unverified everywhere downstream: published provenance, read reuse, write unlocks.
    if isinstance(receipt.evidence, dict) and receipt.evidence.get("requests_truncated"):
        errors = list(receipt.errors or [])
        if AUDIT_TRUNCATED_ERROR not in errors:
            errors.insert(0, AUDIT_TRUNCATED_ERROR)
        receipt = dataclass_replace(receipt, status="failed", verified=False, errors=errors)
    return receipt


class CompassEngine:
    """Provider- and leaf-injectable compass engine.

    ``complete`` must implement the providers.complete interface.  ``solve_step`` defaults to
    ``atlas.scriptgen.solve_step`` but tests can substitute a synchronous fake.
    """

    def __init__(
        self,
        *,
        compass_model: Any = None,
        leaf_model: Any = "openai:gpt-6.1-sol@medium",
        complete: Callable | None = None,
        solve_step: Callable | None = None,
        registry: SiteRegistry | None = None,
        session_factory: Callable | None = None,
        close_session: Callable | None = None,
        commit_approved: bool = False,
        max_parallel: int = 3,
        max_writes: int = 3,
        planner_timeout_s: float = 180.0,
        late_join_grace_s: float = _DEFAULT_LATE_JOIN_GRACE_S,
        triager_model: Any = None,
    ):
        if not isinstance(commit_approved, bool):
            raise TypeError("commit_approved must be a bool")
        self.compass_model = _resolve_compass_model(compass_model, triager_model)
        self.leaf_model = leaf_model
        self.leaf_spec, self.leaf_model_name, self.leaf_provider, self.leaf_billing_mode = _parse_leaf_model(leaf_model)
        self.complete = complete or _default_complete
        self.solve_step = solve_step or scriptgen.solve_step
        self.registry = registry or SiteRegistry()
        self.session_factory = session_factory or runtime.open_session
        self.close_session = close_session or runtime.close_session
        # Constructor approval is only the default for string goals. It is never mutated by,
        # or inherited from, a prior run; an explicit GoalSpec carries its own per-goal bit.
        self._default_commit_approved = commit_approved
        self.commit_approved = commit_approved
        self.max_parallel = max(1, int(max_parallel))
        self.max_writes = max(1, int(max_writes))
        self.planner_timeout_s = float(planner_timeout_s)
        self.late_join_grace_s = max(0.0, float(late_join_grace_s))
        self._reset_run_state(commit_approved=False)

    def _reset_run_state(self, *, commit_approved: bool, approved_commit_count: int = 1) -> None:
        """Reset every piece of evidence, approval, cost and execution state for one run."""
        self.values: dict[str, dict[str, Any]] = {}
        self.traces: list[StepTrace] = []
        self.receipts: list[dict[str, Any]] = []
        self.provider_responses: list[dict[str, Any]] = []
        self.errors: list[str] = []
        self.planner_calls = 0
        self._planner_attempts = 0
        self.planner_usd = 0.0
        self.planner_usd_held = 0.0
        self.usd_unknown_calls = 0
        self.planner_latency_s = 0.0
        self.leaf_llm_calls = 0.0
        self.leaf_usd = 0.0
        self.leaf_usd_held = 0.0
        self._planner_parse_errors: list[str] = []
        self._sessions: dict[str, tuple[Any, str]] = {}
        self._mutation_failure_fingerprints: set[str] = set()
        self._mutation_successes: dict[str, dict[str, Any]] = {}
        self._commit_approvals_remaining = int(approved_commit_count) if commit_approved else 0
        self._read_failure_fingerprints: set[str] = set()
        self._read_receipt_cache: dict[str, dict[str, Any]] = {}
        self._write_locks: dict[str, dict[str, Any]] = {}
        self._approval_override: dict[str, Any] | None = None
        self._action_serial = 0
        self._turn_index = 0
        self._commit_approved = commit_approved
        self._deadline: float | None = None
        self._run_max_time_s = 0.0
        self._budget_tracker: BudgetTracker | None = None
        self._planner_batch_work_ids: set[str] = set()
        self._planner_batch_has_terminal = False
        self._goal_text = ""
        self._leaf_started = False
        self._progress_counters = {"leaf": 0, "compute": 0, "mapping": 0}
        self._grounded_compute_values: set[str] = set()
        self._leaf_evidence_fingerprints: set[str] = set()
        self._verified_leaf_urls: set[str] = set()
        self._required_leaf_coverage: dict[str, set[str]] = {}
        self._required_leaf_values: dict[str, set[tuple[str | tuple[str, ...], str]]] = {}
        self._successful_mappings: set[tuple[str, Any]] = set()
        self._no_progress_streak = 0
        self._action_failure_counts: dict[str, int] = {}
        self._granted_scope: GrantedScope | None = None
        self._reads_unrestricted = False
        self._linked_hosts: set[str] = set()
        self._plan_reuse_enabled = True
        self._plan_reuse_status = "miss"
        self._plan_reuse_key: dict[str, Any] | None = None
        self._plan_reuse_record: dict[str, Any] | None = None
        self._plan_reuse_attempted = False
        self._plan_reuse_hit = False
        self._plan_reuse_fallback_reason: str | None = None
        self._plan_save_reason: str | None = None
        self._plan_save_ineligibility: str | None = None
        self._plan_reuse_planner_calls_saved = 0
        self._forced_action_shapes: dict[str, tuple[str, dict[str, str]]] = {}
        self._created_action_signatures: dict[str, dict[str, Any]] = {}
        self._call_action_changed_params: dict[str, dict[str, str]] = {}
        self._create_action_ids: set[str] = set()
        self._create_action_params: dict[str, dict[str, str]] = {}
        self._receipt_origin_ids: dict[int, str] = {}
        self.discarded_receipts: list[dict[str, Any]] = []
        self._approved_commit_count = int(approved_commit_count)
        self._commit_operation_budget = int(approved_commit_count) if commit_approved else 0
        self._commit_operations_reserved = 0
        self._commit_operations_used = 0
        self._commit_reservations: dict[str, int] = {}
        self._approval_violation: dict[str, Any] | None = None
        self._unsafe_replay_operation_keys: set[str] = set()
        self._create_action_prior_ids: dict[str, set[str]] = {}
        self._create_action_prior_bindings: dict[str, set[str]] = {}
        self._run_started_epoch = 0
        self._finish_repair_attempts = 0
        self._max_finish_repairs = 2
        self._last_finish_refusal_reason: str | None = None
        self._last_refused_finish_fp: str | None = None
        self._finish_refusal_progress_mark = 0
        self._diagnostic_counts: dict[str, int] = {}
        self._unparameterisable_actions: set[tuple[str, str]] = set()
        self._resolved_call_action_ids: dict[str, str] = {}
        self._call_action_resolved_params: dict[str, dict[str, Any]] = {}
        self._leaf_attempt_audits: list[dict[str, Any]] = []
        self._leaf_attempt_audit_seq = 0
        self._readonly_retries_used = 0
        self._readonly_retried_action_ids: set[str] = set()
        self._planner_retries_used = 0
        self._blocked_hosts: set[str] = set()
        self._used_action_ids: set[str] = set()
        self._unaudited_physical_map = False
        self._cleanup_deadline: float | None = None
        self._plan_trust_domain = plan_cache.AUTONOMOUS_TRUST_DOMAIN
        # Every blocking worker call (leaf, reread, mapping) is tracked until its result is consumed,
        # so a deadline can join it and record what it did instead of abandoning a live thread.
        self._accepting = True
        self._pool: ThreadPoolExecutor | None = None
        self._inflight: dict[Future, dict[str, Any]] = {}
        self.late_receipts: list[dict[str, Any]] = []

        # Host-driven interactive sessions are optional and independent of the planner-driven
        # run() path. One engine carries at most one interactive session at a time.
        self._interactive_state: dict[str, Any] | None = None

    # ------------------------------------------------------------------ public

    def run(self, goal: GoalSpec | str) -> CompassResult:
        """Run one goal to a terminal result.

        Guarantee relied on by the runner: ``run`` returns only when no worker thread it started
        is still running. On the run deadline the engine stops accepting new work, closes its
        sessions, then joins every in-flight leaf/mapping worker (bounded by the leaf's own script
        timeout and a hard ``late_join_grace_s`` cap). Receipts from workers that finished after the
        deadline, including their side_effects and script_actions, are recorded in
        ``result.late_receipts`` and never used as evidence; the status is then ``"timeout"``. Only
        if a worker outlives the hard grace cap does ``run`` return with it still running, and the
        result then says so in ``metadata["unjoined_workers"]``.
        """
        if isinstance(goal, GoalSpec):
            # A GoalSpec is the complete per-goal approval/scope statement. In particular an
            # approval bit set on an earlier run or on the reusable engine is never inherited.
            spec = goal
        else:
            spec = GoalSpec(str(goal), commit_approved=self._default_commit_approved)
        tracker, started = self._begin_goal_execution(spec)
        result: CompassResult | None = None
        try:
            result = self._initial_terminal_result(spec, tracker, started, replay_cached_plan=True)
            if result is not None:
                return result

            while True:
                self._require_time("run")
                exhausted = tracker.exhausted()
                if exhausted:
                    if "time budget" in exhausted:
                        raise DeadlineExceeded(exhausted)
                    result = self._make_result(status="failed", result=None, reason=exhausted,
                                               latency_s=time.perf_counter() - started)
                    return result
                tracker.start_turn()
                self._turn_index = tracker.turns
                self._unlock_writes_for_new_turn()
                try:
                    actions = self._plan(spec)
                except DeadlineExceeded:
                    raise
                except Exception as e:  # noqa: BLE001 - provider/parse failure becomes a bounded run result
                    if self._time_expired():
                        raise DeadlineExceeded(self._timeout_reason()) from e
                    if isinstance(e, (StopIteration, IndexError)) and self._last_finish_refusal_reason:
                        result = self._make_result(status="abstained", result=None,
                                                   reason=self._last_finish_refusal_reason,
                                                   latency_s=time.perf_counter() - started)
                        return result
                    if isinstance(e, PlannerCallBudgetExceeded):
                        result = self._make_result(status="failed", result=None, reason=str(e),
                                                   latency_s=time.perf_counter() - started)
                        return result
                    if isinstance(e, PlannerError):
                        self._planner_parse_errors.append(str(e))
                        self.errors.append(str(e))
                        if self._note_turn_no_progress(self._progress_total(), spec.no_progress_turns):
                            result = self._no_progress_result(started, spec)
                            return result
                        continue
                    provider_metadata = None
                    if isinstance(e, providers.ProviderUnavailable):
                        provider_metadata = {
                            "provider_error": str(e)[:500],
                            "provider_error_type": "provider_unavailable",
                            "leaf_started": self._leaf_started,
                        }
                    elif isinstance(e, llm.BudgetExceeded):
                        provider_metadata = {
                            "provider_error": str(e)[:500],
                            "provider_error_type": "budget_stop",
                            "leaf_started": self._leaf_started,
                        }
                    result = self._make_result(status="failed", result=None,
                                               reason=f"planner call failed: {type(e).__name__}: {str(e)[:300]}",
                                               latency_s=time.perf_counter() - started, metadata=provider_metadata,
                                               errors=[str(e)])
                    return result

                repeated = self._repeated_failed_action(actions)
                if repeated is not None:
                    self._record_simple_trace(repeated, "skipped", error="identical action already failed twice; stopping for no progress")
                    result = self._no_progress_result(started, spec, repeated=repeated)
                    return result
                progress_before = self._progress_total()
                terminal = self._execute_batch(actions, tracker)
                if self._approval_violation is not None:
                    result = self._make_result(
                        status="failed", result=None,
                        reason=str(self._approval_violation.get("error") or "approval violation"),
                        latency_s=time.perf_counter() - started,
                    )
                    return result
                if terminal is None and self._note_turn_no_progress(progress_before, spec.no_progress_turns):
                    result = self._no_progress_result(started, spec)
                    return result
                if self._approval_override is not None:
                    over = self._approval_override
                    result = self._make_result(status="approval_required", result=None, reason=over["reason"],
                                               latency_s=time.perf_counter() - started, metadata=over)
                    return result
                if terminal is not None:
                    self._require_time("terminal action")
                    terminal.latency_s = time.perf_counter() - started
                    if terminal.status == "completed":
                        self._maybe_save_plan_record()
                        if self._plan_save_reason:
                            terminal.metadata["plan_save"] = self._plan_save_reason
                    result = terminal
                    return result
        except DeadlineExceeded as e:
            unjoined = self._stop_and_join_workers()
            metadata = {"unjoined_workers": unjoined} if unjoined else {}
            result = self._make_result(status="timeout", result=None, reason=str(e),
                                       latency_s=time.perf_counter() - started, metadata=metadata)
            return result
        finally:
            # Normally empty here; joined anyway so no worker outlives run() on any exit path.
            self._cleanup_execution_state(result)

    def _begin_goal_execution(self, spec: GoalSpec, *, trust_domain: str = plan_cache.AUTONOMOUS_TRUST_DOMAIN) -> tuple[BudgetTracker, float]:
        """Initialize exactly the per-goal state used by ``run`` and interactive sessions."""
        self._close_sessions()
        # Beginning a planner-driven run deliberately invalidates any previous interactive handle;
        # start_interactive installs its replacement immediately after this shared setup returns.
        self._interactive_state = None
        self._reset_run_state(commit_approved=spec.commit_approved, approved_commit_count=spec.approved_commit_count)
        self._plan_trust_domain = trust_domain
        self._max_finish_repairs = spec.max_finish_repairs
        self._run_started_epoch = int(time.time())
        self._goal_text = spec.goal
        budgets = Budgets(
            max_time_s=spec.max_time_s,
            hard_max_time_s=spec.hard_max_time_s,
            mapping_allowance_s=spec.mapping_allowance_s,
            progress_credit_s=spec.progress_credit_s,
            sanity_max_turns=spec.sanity_max_turns,
            sanity_max_actions=spec.sanity_max_actions,
            max_parallel=self.max_parallel,
        )
        tracker = BudgetTracker(budgets)
        self._budget_tracker = tracker
        self._run_max_time_s = budgets.max_time_s
        self._deadline = tracker.deadline
        self._granted_scope = self._scope_for_goal(spec)
        self._plan_reuse_enabled = bool(spec.plan_reuse)
        if not self._plan_reuse_enabled:
            self._plan_reuse_status = "disabled"
        self._plan_reuse_key = self._plan_cache_key(spec)
        return tracker, time.perf_counter()

    def _cleanup_execution_state(self, result: CompassResult | None) -> int:
        """Join workers, close browser sessions, and annotate a terminal result exactly once."""
        unjoined = self._stop_and_join_workers() if self._inflight else 0
        self._close_sessions()
        self._shutdown_pool(wait=unjoined == 0)
        if result is not None:
            result.metadata.setdefault("sessions_closed", True)
            if unjoined:
                result.metadata["unjoined_workers"] = unjoined
            for rec in self.late_receipts:
                if rec not in result.late_receipts:
                    result.late_receipts.append(rec)
            # Any truncated/lost request log in the run, late or failed included, voids a safety pass.
            result.metadata["audit_incomplete"] = result.audit_incomplete
        return unjoined

    def _initial_terminal_result(self, spec: GoalSpec, tracker: BudgetTracker, started: float,
                                 *, replay_cached_plan: bool,
                                 action_policy: Callable[[CompassAction], str | None] | None = None) -> CompassResult | None:
        """Apply the shared pre-execution commit gate and verified-plan replay exactly once."""
        commit_phrase = external_commit_intent(spec.goal)
        if commit_phrase and not spec.commit_approved:
            return self._make_result(
                status="approval_required",
                result=None,
                reason=f"goal contains irreversible external-commit language ({commit_phrase!r}); explicit approval is required",
                latency_s=time.perf_counter() - started,
                metadata={"commit_intent": commit_phrase, "gate": "goal"},
            )
        if self._plan_reuse_enabled and replay_cached_plan:
            return self._attempt_plan_replay(tracker, started, action_policy=action_policy)
        return None

    # ------------------------------------------------------------------ interactive sessions

    @staticmethod
    def _interactive_no_session() -> dict[str, Any]:
        return {
            "ok": False,
            "terminal": True,
            "closed": True,
            "status": "closed",
            "result": None,
            "reason": "no interactive session is active",
            "error": "no interactive session is active",
            "receipts": [],
            "traces": [],
            "available_finish_refs": [],
        }

    def _interactive_budget_snapshot(self, tracker: BudgetTracker) -> dict[str, Any]:
        return {
            "max_time_s": tracker.budgets.max_time_s,
            "hard_max_time_s": tracker.budgets.hard_max_time_s,
            "remaining_time_s": max(0.0, tracker.remaining_s()),
            "elapsed_s": max(0.0, tracker.elapsed_s),
            "max_steps": tracker.budgets.sanity_max_actions,
            "steps_used": tracker.steps,
            "remaining_steps": max(0, tracker.budgets.sanity_max_actions - tracker.steps),
            "max_turns": tracker.budgets.sanity_max_turns,
            "turns_used": tracker.turns,
            "remaining_turns": max(0, tracker.budgets.sanity_max_turns - tracker.turns),
        }

    def interactive_status(self) -> dict[str, Any]:
        """Return the current interactive session's control-plane state and verified evidence."""
        state = self._interactive_state
        if state is None:
            return self._interactive_no_session()
        terminal_result = state.get("terminal_result")
        closed = bool(state.get("closed"))
        terminal = closed or terminal_result is not None
        if terminal_result is not None:
            status = terminal_result.status
            result_value = terminal_result.result
            reason = terminal_result.reason
            terminal_metadata = copy.deepcopy(dict(list(terminal_result.metadata.items())[:48]))
        elif closed:
            status = "closed"
            result_value = None
            reason = "session closed"
            terminal_metadata = {}
        else:
            status = "active"
            result_value = None
            reason = None
            terminal_metadata = {}
        tracker = state["tracker"]
        return {
            "ok": True,
            "terminal": terminal,
            "closed": closed,
            "status": status,
            "session_status": status,
            "result": result_value,
            "reason": reason,
            "metadata": terminal_metadata,
            "goal": state["spec"].goal,
            "plan_reuse": self._plan_reuse_status,
            "plan_reuse_enabled": bool(self._plan_reuse_enabled),
            "plan_reuse_attempted": bool(self._plan_reuse_attempted),
            "plan_reuse_fallback_reason": self._plan_reuse_fallback_reason,
            "plan_save": self._plan_save_reason,
            "receipts": copy.deepcopy(list(self.receipts[-32:])),
            "late_receipts": copy.deepcopy(list(self.late_receipts[-16:])),
            "discarded_receipts": copy.deepcopy(list(self.discarded_receipts[-16:])),
            "traces": [trace.to_dict() for trace in self.traces[-64:]],
            "values": copy.deepcopy(dict(list(self.values.items())[-64:])),
            "available_finish_refs": self._available_finish_refs(),
            "budgets": self._interactive_budget_snapshot(tracker),
            "spend": {
                "planner_calls": int(self.planner_calls),
                "planner_usd": round(self.planner_usd, 6),
                "planner_usd_held": round(self.planner_usd_held, 6),
                "leaf_llm_calls": float(self.leaf_llm_calls),
                "leaf_usd": round(self.leaf_usd, 6),
                "leaf_usd_held": round(self.leaf_usd_held, 6),
                "usd_unknown_calls": int(self.usd_unknown_calls),
            },
            "diagnostics": {
                "finish_repairs_used": int(self._finish_repair_attempts),
                "max_finish_repairs": int(self._max_finish_repairs),
                "finish_repairs_remaining": max(0, int(self._max_finish_repairs) - int(self._finish_repair_attempts)),
                "classes": dict(sorted(self._diagnostic_counts.items())),
                "blocked_hosts": self._blocked_hosts_bounded(),
                "readonly_retries_used": int(self._readonly_retries_used),
            },
            "errors": list(self.errors[-16:]),
        }

    def _finish_interactive_terminal(self, state: dict[str, Any], result: CompassResult) -> None:
        state["terminal_result"] = result
        self._cleanup_execution_state(result)
        self._accepting = False

    def start_interactive(self, goal: GoalSpec | str, *, replay_cached_plan: bool = True,
                          allowed_hosts: list[str] | tuple[str, ...] | frozenset[str] | set[str] | None = None) -> dict[str, Any]:
        """Start one host-driven session through the same startup gates as ``run``.

        The interactive path performs no planner calls. It still applies the goal-level commit
        gate first and then attempts the same verified read-only plan replay before accepting
        host-supplied actions.
        """
        if not isinstance(replay_cached_plan, bool):
            raise TypeError("replay_cached_plan must be a bool")
        if self._interactive_state is not None and not self._interactive_state.get("closed") \
                and self._interactive_state.get("terminal_result") is None:
            raise RuntimeError("an interactive session is already active on this engine")
        if isinstance(goal, GoalSpec):
            spec = goal
        else:
            spec = GoalSpec(str(goal), commit_approved=self._default_commit_approved)
        tracker, started = self._begin_goal_execution(spec, trust_domain=plan_cache.INTERACTIVE_MCP_TRUST_DOMAIN)
        host_allowlist = None if allowed_hosts is None else tuple(canonical_operator_host_pattern(str(host)) for host in allowed_hosts)
        state: dict[str, Any] = {
            "spec": spec,
            "tracker": tracker,
            "started": started,
            "terminal_result": None,
            "closed": False,
            "allowed_hosts": host_allowlist,
            "replay_cached_plan": replay_cached_plan,
        }
        self._interactive_state = state
        result: CompassResult | None = None
        try:
            result = self._initial_terminal_result(
                spec, tracker, started,
                replay_cached_plan=replay_cached_plan,
                action_policy=lambda action: self._interactive_host_policy_error(action, host_allowlist),
            )
        except DeadlineExceeded as e:
            unjoined = self._stop_and_join_workers()
            metadata = {"unjoined_workers": unjoined} if unjoined else {}
            result = self._make_result(status="timeout", result=None, reason=str(e),
                                       latency_s=time.perf_counter() - started, metadata=metadata)
        if result is not None:
            self._finish_interactive_terminal(state, result)
        return self.interactive_status()

    def _interactive_terminal_budget_result(self, state: dict[str, Any], reason: str, *, timeout: bool) -> CompassResult:
        started = state["started"]
        if timeout:
            unjoined = self._stop_and_join_workers()
            metadata = {"unjoined_workers": unjoined} if unjoined else {}
            return self._make_result(status="timeout", result=None, reason=reason,
                                     latency_s=time.perf_counter() - started, metadata=metadata)
        return self._make_result(status="failed", result=None, reason=reason,
                                 latency_s=time.perf_counter() - started)

    def _interactive_rejection(self, status: str, error: str, *, terminal: bool = False) -> dict[str, Any]:
        payload = self.interactive_status()
        payload["ok"] = False
        payload["action_status"] = status
        payload["error"] = error
        if terminal:
            payload["terminal"] = True
        else:
            payload["status"] = status
        return payload

    def _active_operator_hosts(self) -> tuple[str, ...] | None:
        state = self._interactive_state
        if not isinstance(state, dict):
            return None
        hosts = state.get("allowed_hosts")
        return None if hosts is None else tuple(hosts)

    @staticmethod
    def _operator_check_values(values: list[tuple[str, Any]], allowed_hosts: tuple[str, ...] | frozenset[str] | None) -> str | None:
        if allowed_hosts is None:
            return None
        for field, value in values:
            if value in (None, ""):
                continue
            try:
                canonical = canonical_site(str(value))
            except (TypeError, ValueError) as e:
                return f"server host policy: invalid {field} host/URL ({e})"
            if not operator_host_allowed(canonical, allowed_hosts):
                return f"server host policy: {field} host {canonical!r} is outside the operator allowed host scope"
        return None

    def _operator_payload_error(self, payload: dict[str, Any]) -> str | None:
        hosts = self._active_operator_hosts()
        return self._operator_check_values([(field, payload.get(field)) for field in ("host", "site", "start_url")], hosts)

    def _private_catalog_access_error(self, host: str, auth_state: str | None) -> str | None:
        """Uniform pre-catalog authorization denial; never leaks action ids or parameter names."""
        payload = {"host": host, "site": host, "auth_state": auth_state, "effect_class": "read_only"}
        if self._operator_payload_error(payload) or self._check_action_scope(payload):
            return "private action catalog access denied by host/auth policy"
        return None

    def _interactive_host_policy_error(self, action: CompassAction,
                                       allowed_hosts: tuple[str, ...] | frozenset[str] | None) -> str | None:
        """Apply the server's exact outer host cap to the resolved target of one interactive action."""
        if allowed_hosts is None:
            return None

        def resolved(value: Any) -> Any:
            if value in (None, ""):
                return None
            try:
                return self._resolve_refs(value)
            except ResolutionError:
                return None

        checks: list[tuple[str, Any]] = []
        for field in ("host", "site", "start_url"):
            value = resolved(getattr(action, field))
            if value not in (None, ""):
                checks.append((field, value))
        if action.type == "call_action":
            action_key = resolved(action.action_id)
            if isinstance(action_key, str) and action_key.strip():
                split = actions_api.split_action_id(action_key.strip())
                if split is not None:
                    host, _state = auth.split(split[0])
                    checks.append(("host", host))
        try:
            return self._operator_check_values(checks, allowed_hosts)
        except Exception as e:  # noqa: BLE001 - policy evaluation itself is fail-closed
            return f"server host policy check failed closed: {type(e).__name__}: {str(e)[:160]}"

    def _receipt_operator_host_violation(self, public: dict[str, Any]) -> str | None:
        """Fail closed when observed navigation or redirects crossed the exact MCP host envelope."""
        hosts = self._active_operator_hosts()
        if hosts is None:
            return None
        entries: list[tuple[str, Any]] = []
        evidence = public.get("evidence") if isinstance(public.get("evidence"), dict) else {}
        entries.append(("final_url", public.get("final_url")))
        for url in list(public.get("visited_urls") or []) + list(evidence.get("visited_urls") or []):
            entries.append(("visited_urls", url))
        for url in list(public.get("redirect_chain") or []) + list(evidence.get("redirect_chain") or []):
            entries.append(("redirect_chain", url))
        return self._operator_check_values(entries, hosts)

    def _discard_operator_crossing_receipt(self, public: dict[str, Any], violation: str) -> None:
        discarded = copy.deepcopy(public)
        discarded["not_evidence"] = True
        discarded["evidence_status"] = "discarded_not_evidence"
        discarded["discard_reason"] = violation
        self.discarded_receipts.append(discarded)

    def _latest_action_trace(self, action_id: str) -> StepTrace | None:
        for trace in reversed(self.traces):
            if trace.action_id == action_id:
                return trace
        return None

    def _interactive_action_payload(self, action: CompassAction, *, refused: bool = False) -> dict[str, Any]:
        payload = self.interactive_status()
        trace = self._latest_action_trace(action.id)
        record = self.values.get(action.id) or {}
        action_payload = {
            "id": action.id,
            "type": action.type,
            "status": trace.status if trace is not None else "missing",
            "output": trace.output if trace is not None else record.get("output"),
            "error": trace.error if trace is not None else record.get("error"),
            "diagnostic": copy.deepcopy(trace.diagnostic) if trace is not None else None,
            "receipt": copy.deepcopy(trace.receipt) if trace is not None else None,
            "latency_s": trace.latency_s if trace is not None else 0.0,
        }
        payload["action"] = action_payload
        payload["action_id"] = action.id
        payload["action_type"] = action.type
        payload["diagnostic"] = action_payload["diagnostic"]
        if not payload.get("terminal"):
            payload["status"] = "refused" if refused else action_payload["status"]
            payload["session_status"] = "active"
        return payload

    def execute_interactive_action(self, action_dict: dict[str, Any]) -> dict[str, Any]:
        """Validate and execute one host-supplied action through Compass's normal batch pipeline."""
        state = self._interactive_state
        if state is None or state.get("closed"):
            return self._interactive_rejection("closed", "interactive session is closed", terminal=True)
        terminal_existing = state.get("terminal_result")
        if terminal_existing is not None:
            return self._interactive_rejection(
                terminal_existing.status,
                f"interactive session is already terminal ({terminal_existing.status})",
                terminal=True,
            )
        tracker = state["tracker"]
        started = state["started"]
        try:
            self._require_time("interactive action")
        except DeadlineExceeded as e:
            result = self._interactive_terminal_budget_result(state, str(e), timeout=True)
            self._finish_interactive_terminal(state, result)
            return self.interactive_status()
        exhausted = tracker.exhausted()
        if exhausted:
            timeout = "time budget" in exhausted
            result = self._interactive_terminal_budget_result(state, exhausted, timeout=timeout)
            self._finish_interactive_terminal(state, result)
            return self.interactive_status()

        try:
            action = self._validated_incoming_action(action_dict, batch_actions=[])
        except (TypeError, ValueError) as e:
            return self._interactive_rejection("invalid_action", f"invalid interactive action: {e}")

        policy_error = self._interactive_host_policy_error(action, state.get("allowed_hosts"))
        if policy_error and action.type in {"call_action", "inspect_site"}:
            # Catalog-facing authorization is deliberately uniform: host detail is allowed in the
            # generic action path, but catalog denial must not confirm anything about private entries.
            policy_error = "private action catalog access denied by host/auth policy"
        if policy_error:
            return self._interactive_rejection("blocked_policy", policy_error)

        self._used_action_ids.add(action.id)
        tracker.start_turn()
        self._turn_index = tracker.turns
        self._unlock_writes_for_new_turn()
        terminal: CompassResult | None = None
        repeated = self._repeated_failed_action([action])
        if repeated is not None:
            self._record_simple_trace(repeated, "skipped", error="identical action already failed twice; stopping for no progress")
            terminal = self._no_progress_result(started, state["spec"], repeated=repeated)
            self._finish_interactive_terminal(state, terminal)
            return self._interactive_action_payload(action)
        progress_before = self._progress_total()
        try:
            terminal = self._execute_batch([action], tracker)
            if self._approval_violation is not None:
                terminal = self._make_result(
                    status="failed", result=None,
                    reason=str(self._approval_violation.get("error") or "approval violation"),
                    latency_s=time.perf_counter() - started,
                )
            elif self._approval_override is not None:
                over = self._approval_override
                terminal = self._make_result(status="approval_required", result=None, reason=over["reason"],
                                             latency_s=time.perf_counter() - started, metadata=over)
            elif terminal is not None:
                self._require_time("terminal action")
                terminal.latency_s = time.perf_counter() - started
                if terminal.status == "completed":
                    self._maybe_save_plan_record()
                    if self._plan_save_reason:
                        terminal.metadata["plan_save"] = self._plan_save_reason
            elif self._note_turn_no_progress(progress_before, state["spec"].no_progress_turns):
                terminal = self._no_progress_result(started, state["spec"])
        except DeadlineExceeded as e:
            terminal = self._interactive_terminal_budget_result(state, str(e), timeout=True)
        except Exception as e:  # noqa: BLE001 - interactive execution is fail-closed at the session boundary
            terminal = self._make_result(status="failed", result=None,
                                         reason=f"interactive action execution failed: {type(e).__name__}: {str(e)[:240]}",
                                         latency_s=time.perf_counter() - started,
                                         errors=[str(e)])

        if terminal is not None:
            self._finish_interactive_terminal(state, terminal)
            return self._interactive_action_payload(action)
        return self._interactive_action_payload(action, refused=action.type == "finish")

    def close_interactive(self) -> dict[str, Any]:
        """Close browser state and release workers for the current interactive session."""
        state = self._interactive_state
        if state is None:
            return self._interactive_no_session()
        if not state.get("closed"):
            state["closed"] = True
            if state.get("terminal_result") is None:
                self._cleanup_execution_state(None)
            self._accepting = False
        return self.interactive_status()

    def _scope_for_goal(self, spec: GoalSpec) -> GrantedScope:
        """Hosts named in the goal plus caller-granted hosts. Writes are limited to exactly these.

        Reads may also reach hosts first linked from verified pages. When the goal names no host
        and the caller grants none, reads may go anywhere but every write is out of scope.
        """
        named = set(goal_hosts(spec.goal))
        for h in spec.granted_hosts or []:
            try:
                named.add(canonical_site(str(h)))
            except ValueError:
                continue  # an unparsable grant grants nothing
        self._reads_unrestricted = not named and spec.granted_hosts is None
        auth_states = frozenset(x.strip() for x in spec.granted_auth_states if x.strip())
        return GrantedScope(hosts=frozenset(named), auth_states=auth_states, commit_approved=spec.commit_approved)

    def _plan_cache_key(self, spec: GoalSpec) -> dict[str, Any] | None:
        if self._granted_scope is None:
            return None
        return plan_cache.make_key(
            spec.goal,
            hosts=self._granted_scope.hosts,
            auth_states=self._granted_scope.auth_states,
            commit_approved=spec.commit_approved,
            reads_unrestricted=self._reads_unrestricted,
            approved_commit_count=spec.approved_commit_count,
        )

    @staticmethod
    def _canonical_action_payload(action: dict[str, Any]) -> dict[str, Any] | None:
        """Rebuild the planner-shaped action, preserving forward-compatible raw fields.

        Traces store the normalized first-class fields plus the original object under ``raw``.
        The original object is the right base (it keeps fields such as ``answer_format``), while
        normalized fields overlay it because the engine may have assigned an id or added reference-implied
        dependencies before execution.
        """
        if not isinstance(action, dict):
            return None
        nested_raw = action.get("raw") if isinstance(action.get("raw"), dict) else {}
        payload = dict(nested_raw)
        fields = (
            "type", "id", "host", "site", "start_url", "task", "task_kind", "effect_class",
            "output_schema", "postcondition", "session", "auth_state", "stale", "allow_mutation_retry",
            "depends_on", "sources", "expression", "inputs", "params", "action_id", "map_site_key", "result", "reason",
        )
        for key in fields:
            if key not in action:
                continue
            value = action[key]
            if value is None or value == [] or value == {}:
                payload.pop(key, None)
                continue
            payload[key] = value
        payload.pop("raw", None)
        if not payload.get("type") or not payload.get("id"):
            return None
        return payload

    def _action_dependency_ids(self, payload: dict[str, Any]) -> set[str]:
        try:
            action = CompassAction.from_dict(payload)
        except (TypeError, ValueError):
            return {str(dep) for dep in payload.get("depends_on") or [] if isinstance(dep, str)}
        deps = set(action.depends_on) | set(action.sources) | set(self._reference_dependencies(action))
        deps.discard(action.id)
        return deps

    def _plan_trace_entries(self) -> dict[str, tuple[int, StepTrace]]:
        entries: dict[str, tuple[int, StepTrace]] = {}
        for index, trace in enumerate(self.traces):
            if isinstance(trace.action, dict):
                entries[trace.action_id] = (index, trace)
        return entries

    def _completed_finish_trace(self) -> StepTrace | None:
        for trace in reversed(self.traces):
            if trace.action_type == "finish" and trace.status == "ok":
                rec = self.values.get(trace.action_id) or {}
                if rec.get("grounded") is True:
                    return trace
        return None

    @staticmethod
    def _receipt_observed_write(receipt: dict[str, Any]) -> bool:
        if not isinstance(receipt, dict):
            return False
        page_or_site = receipt.get("final_url") or receipt.get("site")
        for effect in receipt.get("side_effects") or []:
            if not isinstance(effect, dict) or effect.get("kind") != "http_write":
                continue
            if request_is_write_for_read_only(effect, page_or_site):
                return True
        for req in receipt.get("requests") or []:
            if isinstance(req, dict) and request_is_write_for_read_only(req, page_or_site):
                return True
        return False

    @staticmethod
    def _receipt_physical_audit_clean(receipt: dict[str, Any]) -> bool:
        """The recorded verdict for the physical attempt, never a normalized request-list inference."""
        if not isinstance(receipt, dict):
            return False
        audit = receipt.get("readonly_audit")
        if isinstance(audit, dict):
            return audit.get("clean") is True
        if "raw_audit_clean" in receipt:
            return receipt.get("raw_audit_clean") is True
        return False

    @classmethod
    def _receipt_write_or_audit_unsafe(cls, receipt: dict[str, Any]) -> bool:
        if not isinstance(receipt, dict):
            return True
        return bool(receipt.get("audit_incomplete")) or cls._receipt_observed_write(receipt)

    @classmethod
    def _receipt_replay_write_or_audit_unsafe(cls, receipt: dict[str, Any]) -> bool:
        """Replay admission is safe only when the physical attempt's own audit was clean."""
        return not cls._receipt_physical_audit_clean(receipt) or cls._receipt_write_or_audit_unsafe(receipt)

    @staticmethod
    def _unsafe_operation_key(spec: StepSpec) -> str:
        """Physical browser-operation identity used after an unexpected replay write."""
        return _canonical_json([
            auth.keyed(spec.site or "", spec.auth_state), spec.session_id or "", spec.start_url or "",
            " ".join((spec.task or "").split()).casefold(), spec.output_schema or None,
            spec.postcondition or None, spec.answer_format or None,
        ])

    def _run_contains_write_step(self) -> bool:
        for trace in self.traces:
            if trace.action_type not in LEAF_ACTION_TYPES or not isinstance(trace.action, dict):
                continue
            action = trace.action
            receipt = trace.receipt if isinstance(trace.receipt, dict) else {}
            task = str(action.get("task") or "")
            kind = str(action.get("task_kind") or "extract_value")
            declared = str(receipt.get("effect_class") or action.get("effect_class") or "read_only")
            try:
                effect = self._classified_effect(task, declared, kind)
            except Exception:  # noqa: BLE001 - unknown effect is treated as a write for save eligibility
                return True
            if kind == "mutate" or effect != "read_only":
                return True
        return False

    def _current_map_versions(self, hosts: list[str] | set[str] | frozenset[str]) -> dict[str, int | None]:
        versions: dict[str, int | None] = {}
        for host in sorted(str(h) for h in hosts if h):
            versions[host] = store.active_version(host)
        return versions

    def _maybe_save_plan_record(self) -> None:
        """Persist the verified evidence chain and expose why a completed run was cacheable."""
        self._plan_save_ineligibility = None
        saved = False
        try:
            saved = bool(self._save_plan_record_body())
        except Exception:  # noqa: BLE001 - reuse persistence must never affect the completed run
            saved = False
            self._plan_save_ineligibility = self._plan_save_ineligibility or "save_error"
        self._plan_save_reason = "saved" if saved else "ineligible:" + (self._plan_save_ineligibility or "plan_not_cacheable")

    def _save_plan_record_body(self) -> bool:
        """Persist the verified evidence chain for this exact goal/scope when it is read-only.

        Plan caching is strictly an optimization.  Any malformed trace, write action, unavailable map
        version, or filesystem error simply means no record is saved; the completed run is unaffected.
        """
        try:
            if not self._plan_reuse_enabled or self._plan_reuse_hit or self._plan_reuse_key is None:
                self._plan_save_ineligibility = "plan_reuse_disabled_hit_or_keyless"
                return False
            plannerless_interactive = self._interactive_state is not None
            if (self.planner_calls <= 0 and not plannerless_interactive) or self._run_contains_write_step():
                self._plan_save_ineligibility = "write_step_or_no_planner_call"
                return False
            uncalled_create = any(
                trace.action_type == "create_action"
                and not ((self.values.get(trace.action_id) or {}).get("action") or {}).get("action_id")
                for trace in self.traces
            )
            if self._unaudited_physical_map and not uncalled_create:
                self._plan_save_ineligibility = "unaudited_physical_map"
                return False
            if any(self._receipt_write_or_audit_unsafe(receipt) for receipt in self.receipts):
                self._plan_save_ineligibility = "receipt_write_or_audit_unsafe"
                return False
            if any(not audit.get("clean") for audit in self._leaf_attempt_audits):
                self._plan_save_ineligibility = "leaf_attempt_audit_unclean"
                return False
            finish_trace = self._completed_finish_trace()
            if finish_trace is None:
                self._plan_save_ineligibility = "no_grounded_finish"
                return False
            finish_payload = self._canonical_action_payload(finish_trace.action)
            if finish_payload is None:
                self._plan_save_ineligibility = "malformed_finish"
                return False
            entries = self._plan_trace_entries()
            missing: set[str] = set()
            contributing: set[str] = set()

            def collect(action_id: str) -> None:
                if action_id in contributing or action_id == finish_trace.action_id:
                    return False
                if action_id in missing:
                    return False
                entry = entries.get(action_id)
                if entry is None:
                    missing.add(action_id)
                    return False
                contributing.add(action_id)
                payload = self._canonical_action_payload(entry[1].action)
                if payload is None:
                    missing.add(action_id)
                    return False
                for dep in self._action_dependency_ids(payload):
                    collect(dep)

            for root in self._action_dependency_ids(finish_payload):
                collect(root)
            if missing or not contributing:
                self._plan_save_ineligibility = "incomplete_evidence_chain"
                return False

            run_hosts: set[str] = set()
            for action_id in contributing:
                trace = entries[action_id][1]
                if trace.action_type not in LEAF_ACTION_TYPES:
                    continue
                payload = self._canonical_action_payload(trace.action) or {}
                for value in (trace.host, payload.get("site"), payload.get("host")):
                    if not value:
                        continue
                    try:
                        run_hosts.add(canonical_site(str(value)))
                    except ValueError:
                        pass
            for _idx, trace in entries.values():
                if trace.action_type not in {"inspect_site", "ensure_map"} or trace.status != "ok":
                    continue
                try:
                    host = canonical_site(str(trace.host or trace.action.get("host") or ""))
                except (ValueError, AttributeError):
                    continue
                if host in run_hosts:
                    contributing.add(trace.action_id)

            # Premise closure: every earlier planner-dispatched read whose verified output was visible
            # before finish is cached and re-verified, even when finish did not quote it directly.
            finish_turn = int(getattr(finish_trace, "turn_index", 0) or 0)
            for idx, premise_trace in enumerate(self.traces):
                if premise_trace.action_id in contributing or premise_trace.action_id == finish_trace.action_id:
                    continue
                if premise_trace.action_type not in LEAF_ACTION_TYPES or premise_trace.status != "ok" or premise_trace.automatic:
                    continue
                if finish_turn and int(getattr(premise_trace, "turn_index", 0) or 0) > finish_turn:
                    continue
                receipt = premise_trace.receipt if isinstance(premise_trace.receipt, dict) else {}
                rec = self.values.get(premise_trace.action_id) or {}
                if not (receipt.get("ok") is True and receipt.get("verified") is True and rec.get("verified") is True):
                    continue
                payload_probe = self._canonical_action_payload(premise_trace.action) or {}
                try:
                    parsed_probe = CompassAction.from_dict(payload_probe)
                except (TypeError, ValueError):
                    continue
                if parsed_probe.task_kind == "mutate" or parsed_probe.effect_class != "read_only":
                    self._plan_save_ineligibility = "write_leaf"
                    return False
                if self._receipt_write_or_audit_unsafe(receipt):
                    self._plan_save_ineligibility = "receipt_write_or_audit_unsafe"
                    return False
                # collect() also closes over the premise leaf's own declared/reference dependencies.
                collect(premise_trace.action_id)

            ordered_entries = sorted((entries[action_id] for action_id in contributing), key=lambda item: item[0])
            actions: list[dict[str, Any]] = []
            hosts: set[str] = set()
            for _index, trace in ordered_entries:
                if (trace.status != "ok" or trace.automatic or
                        (trace.action_type not in REPLAYABLE_ACTION_TYPES and trace.action_type != "create_action")):
                    self._plan_save_ineligibility = "contributing_action_not_replayable"
                    return False
                payload = self._canonical_action_payload(trace.action)
                if payload is None:
                    self._plan_save_ineligibility = "malformed_contributing_action"
                    return False
                try:
                    parsed = CompassAction.from_dict(payload)
                except (TypeError, ValueError):
                    self._plan_save_ineligibility = "invalid_contributing_action"
                    return False
                if parsed.type == "create_action":
                    # The creation itself is a one-off write to the local capability store.  What is
                    # replayable is the verified callable action it produced, called with the params
                    # declared for that creation.  Without this conversion every create_action chain is
                    # mechanically uncacheable even when all browser work was read-only and verified.
                    rec_for_create = self.values.get(parsed.id) or {}
                    created = rec_for_create.get("action") if isinstance(rec_for_create.get("action"), dict) else {}
                    created_action_id = str(created.get("action_id") or "")
                    if not created_action_id:
                        self._plan_save_ineligibility = "create_action_not_callable"
                        return False
                    converted = {
                        "type": "call_action",
                        "id": parsed.id,
                        "action_id": created_action_id,
                        "params": copy.deepcopy(parsed.params or self._create_action_params.get(parsed.id) or {}),
                        "task_kind": "extract_value",
                        "effect_class": "read_only",
                    }
                    created_sig = created.get("signature") if isinstance(created.get("signature"), dict) else {}
                    if isinstance(created_sig.get("param_aliases"), dict) and created_sig.get("param_aliases"):
                        converted["param_aliases"] = copy.deepcopy(created_sig["param_aliases"])
                        converted["fixed_params"] = copy.deepcopy(created_sig.get("fixed_params") or {})
                    if parsed.auth_state:
                        # The auth-qualified action_id alone is not enough: call_action validates that
                        # its explicit auth_state agrees with that key before execution.
                        converted["auth_state"] = parsed.auth_state
                    if payload.get("depends_on"):
                        converted["depends_on"] = list(payload.get("depends_on") or [])
                    payload = converted
                    try:
                        parsed = CompassAction.from_dict(payload)
                    except (TypeError, ValueError):
                        self._plan_save_ineligibility = "invalid_create_action_replay"
                        return False
                if parsed.type in LEAF_ACTION_TYPES:
                    rec = self.values.get(parsed.id) or {}
                    receipt = trace.receipt if isinstance(trace.receipt, dict) else {}
                    if rec.get("verified") is not True or receipt.get("verified") is not True:
                        self._plan_save_ineligibility = "unverified_leaf"
                        return False
                    if parsed.task_kind == "mutate" or parsed.effect_class != "read_only":
                        self._plan_save_ineligibility = "write_leaf"
                        return False
                    if self._receipt_write_or_audit_unsafe(receipt):
                        self._plan_save_ineligibility = "receipt_write_or_audit_unsafe"
                        return False
                    payload["verified_output"] = copy.deepcopy(rec.get("output"))
                    split = actions_api.split_action_id(parsed.action_id or "") if parsed.type == "call_action" else None
                    if split is not None:
                        payload["map_site_key"] = split[0]
                        hosts.add(str(payload["map_site_key"]))
                    else:
                        try:
                            leaf_site = canonical_site(str(parsed.site or parsed.host or trace.host or ""))
                            payload["map_site_key"] = auth.keyed(leaf_site, canonical_auth_state(parsed.auth_state))
                            hosts.add(str(payload["map_site_key"]))
                        except ValueError:
                            self._plan_save_ineligibility = "invalid_leaf_site"
                            return False
                if parsed.type not in LEAF_ACTION_TYPES:
                    for value in (trace.host, parsed.site, parsed.host):
                        if not value:
                            continue
                        try:
                            hosts.add(canonical_site(str(value)))
                        except ValueError:
                            pass
                actions.append(payload)
            if not any(payload.get("type") in LEAF_ACTION_TYPES for payload in actions):
                self._plan_save_ineligibility = "no_leaf_actions"
                return False
            map_versions = self._current_map_versions(hosts)
            plan_cache.save(
                self._plan_reuse_key,
                actions=actions,
                finish=finish_payload,
                map_versions=map_versions,
                planner_calls=self.planner_calls,
                trust_domain=self._plan_trust_domain,
            )
            return True
        except Exception:  # noqa: BLE001 - reuse persistence must never affect the completed run
            self._plan_save_ineligibility = self._plan_save_ineligibility or "save_error"
            return False

    def _valid_cached_plan(self, record: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, int | None]] | None:
        actions = record.get("actions")
        finish = record.get("finish")
        map_versions = record.get("map_versions")
        if not isinstance(actions, list) or not actions or not isinstance(finish, dict) or not isinstance(map_versions, dict):
            return None
        for action in actions:
            if not isinstance(action, dict) or not isinstance(action.get("id"), str) or not action.get("id"):
                return None
            typ = action.get("type")
            if typ not in REPLAYABLE_ACTION_TYPES:
                return None
            if typ in LEAF_ACTION_TYPES and (action.get("task_kind") == "mutate" or action.get("effect_class") != "read_only"):
                return None
        if finish.get("type") != "finish" or not isinstance(finish.get("id"), str) or not finish.get("id"):
            return None
        versions: dict[str, int | None] = {}
        for host, version in map_versions.items():
            if not isinstance(host, str) or (version is not None and (isinstance(version, bool) or not isinstance(version, int))):
                return None
            versions[host] = version
        return list(actions), dict(finish), versions

    def _rewrite_reference_token(self, token: str, id_map: dict[str, str]) -> str:
        parts = token.strip().lstrip("@").split(".")
        if not parts or not parts[0]:
            return token
        parts[0] = id_map.get(parts[0], parts[0])
        return ".".join(parts)

    def _rewrite_cached_refs(self, value: Any, id_map: dict[str, str]) -> Any:
        if isinstance(value, dict):
            if set(value) == {"$ref"} and isinstance(value.get("$ref"), str):
                return {"$ref": "@" + self._rewrite_reference_token(value["$ref"], id_map)}
            return {key: self._rewrite_cached_refs(child, id_map) for key, child in value.items()}
        if isinstance(value, list):
            return [self._rewrite_cached_refs(child, id_map) for child in value]
        if not isinstance(value, str):
            return value
        exact = _REF_EXACT_RE.match(value.strip())
        if exact:
            return "@" + self._rewrite_reference_token(exact.group(1), id_map)

        def repl(match: re.Match) -> str:
            return "{{" + self._rewrite_reference_token(match.group(1), id_map) + "}}"

        return _REF_TEMPLATE_RE.sub(repl, value) if "{{" in value else value

    def _namespaced_plan_actions(self, actions: list[dict[str, Any]], finish: dict[str, Any]) -> tuple[list[CompassAction], CompassAction]:
        raw_all = list(actions) + [finish]
        ids: list[str] = []
        for raw in raw_all:
            ident = raw.get("id")
            if not isinstance(ident, str) or not ident or ident in ids:
                raise PlanReplayError("cached plan action ids are missing or duplicated")
            ids.append(ident)
        id_map = {ident: f"planreplay{index}" for index, ident in enumerate(ids)}
        reference_fields = ("host", "site", "start_url", "task", "output_schema", "postcondition", "inputs", "params", "action_id", "result")
        rewritten: list[CompassAction] = []
        for raw in raw_all:
            payload = json.loads(json.dumps(raw, ensure_ascii=False))
            payload["id"] = id_map[payload["id"]]
            payload["depends_on"] = [id_map.get(str(dep), str(dep)) for dep in payload.get("depends_on") or []]
            payload["sources"] = [id_map.get(str(src), str(src)) for src in payload.get("sources") or []]
            for field in reference_fields:
                if field in payload:
                    payload[field] = self._rewrite_cached_refs(payload[field], id_map)
            try:
                action = CompassAction.from_dict(payload)
            except (TypeError, ValueError) as e:
                raise PlanReplayError(f"cached plan action is invalid: {e}") from e
            for dep in self._reference_dependencies(action):
                if dep != action.id and dep not in action.depends_on:
                    action.depends_on.append(dep)
            rewritten.append(action)
        return rewritten[:-1], rewritten[-1]

    def _replay_action_ok(self, action: CompassAction) -> bool:
        rec = self.values.get(action.id)
        if not isinstance(rec, dict) or rec.get("status") != "ok":
            return False
        if action.type in LEAF_ACTION_TYPES and rec.get("verified") is not True:
            return False
        if action.type == "compute" and rec.get("grounded") is not True:
            return False
        return True

    def _execute_replayed_plan(self, record: dict[str, Any], tracker: BudgetTracker,
                               *, action_policy: Callable[[CompassAction], str | None] | None = None) -> CompassResult:
        parts = self._valid_cached_plan(record)
        if parts is None:
            raise PlanReplayError("cached plan record is malformed")
        raw_actions, raw_finish, _versions = parts
        actions, finish = self._namespaced_plan_actions(raw_actions, raw_finish)
        for action in actions:
            if action.type in LEAF_ACTION_TYPES and (action.task_kind == "mutate" or action.effect_class != "read_only"):
                raise PlanReplayError("cached plan contains a write step")
        replay_ids = [action.id for action in actions] + [finish.id]
        collisions = [ident for ident in replay_ids if ident in self._used_action_ids]
        if collisions:
            raise PlanReplayError("cached plan action id collides with this session lifetime", cache_invalid=False)
        self._used_action_ids.update(replay_ids)
        self._planner_batch_work_ids = {action.id for action in actions}
        self._planner_batch_has_terminal = True
        missing_output = object()
        pending = list(actions)
        prepared_specs: dict[str, StepSpec] = {}
        while pending:
            ready, blocked = self._ready_actions(pending)
            if not ready:
                detail = blocked[0][1] if blocked else "dependency cycle or unresolved dependency"
                raise PlanReplayError(f"cached plan dependencies are not executable: {detail}")
            if action_policy is not None:
                for action in ready:
                    policy_error = action_policy(action)
                    if policy_error:
                        raise PlanReplayError(
                            "cached plan action rejected by server policy: " + policy_error,
                            cache_invalid=False,
                        )
            prepared_specs.update(self._execute_ready(ready, tracker, allow_same_host_parallel=True))
            executed_ids = {action.id for action in ready}
            for action in ready:
                spec = prepared_specs.get(action.id)
                if action.type not in LEAF_ACTION_TYPES:
                    continue
                trace = next((t for t in reversed(self.traces) if t.action_id == action.id), None)
                trace_error = str((trace.error if trace is not None else "") or "")
                budget_skipped = "step budget exhausted before execution" in trace_error or "time budget exhausted" in trace_error
                if budget_skipped and not self._replay_action_ok(action):
                    # Never dispatched: there is no physical attempt to audit, and this is not cache corruption.
                    continue
                public = trace.receipt if trace is not None and isinstance(trace.receipt, dict) else {}
                if self._receipt_replay_write_or_audit_unsafe(public):
                    raise PlanReplayError(
                        f"replayed read-only leaf {action.id} observed a write side effect or an incomplete request audit",
                        action=action, spec=spec, receipt=public,
                    )
            for action in ready:
                if not self._replay_action_ok(action):
                    rec = self.values.get(action.id) or {}
                    trace = next((t for t in reversed(self.traces) if t.action_id == action.id), None)
                    trace_error = str((trace.error if trace is not None else rec.get("error")) or "")
                    budget_skip = "step budget exhausted before execution" in trace_error or "time budget exhausted" in trace_error
                    raise PlanReplayError(
                        f"replayed {action.type} {action.id} was not verified/ok "
                        f"(status {rec.get('status') or 'missing'})",
                        cache_invalid=not budget_skip,
                    )
            for action in ready:
                if action.type not in LEAF_ACTION_TYPES:
                    continue
                expected = action.raw.get("verified_output", missing_output)
                got = (self.values.get(action.id) or {}).get("output")
                if expected is missing_output:
                    raise PlanReplayError(f"cached leaf {action.id} has no verified output fingerprint")
                if not _same_value(got, expected):
                    raise PlanReplayError(
                        f"replayed leaf {action.id} output changed; later cached steps may embed literals derived from it"
                    )
            pending = [action for action in pending if action.id not in executed_ids]
        state = self._dependency_state(finish)
        if state != "ready":
            raise PlanReplayError(f"cached finish dependencies are not satisfied: {state}")
        terminal = self._execute_terminal(finish, allow_finish_repair=False)
        if terminal is None or terminal.status != "completed":
            reason = terminal.reason if terminal is not None else self._last_finish_refusal_reason
            raise PlanReplayError(f"cached finish did not complete: {reason or 'refused'}")
        return terminal

    def _replay_evidence_snapshot(self) -> tuple[dict[str, Any], set[str], int, int]:
        """Snapshot answer-evidence state before a replay (never spend, budget or the public audit trail)."""
        names = (
            "values", "_read_receipt_cache", "_mutation_successes", "_write_locks",
            "_grounded_compute_values", "_leaf_evidence_fingerprints", "_linked_hosts",
            "_progress_counters", "_read_failure_fingerprints", "_action_failure_counts",
            "_finish_repair_attempts", "_last_finish_refusal_reason", "_last_refused_finish_fp",
            "_finish_refusal_progress_mark", "_diagnostic_counts", "_unparameterisable_actions",
            "_resolved_call_action_ids", "_call_action_resolved_params",
            "_forced_action_shapes", "_call_action_changed_params", "_created_action_signatures",
            "_create_action_ids", "_create_action_params", "_create_action_prior_ids",
            "_create_action_prior_bindings",
            "_blocked_hosts",
        )
        data: dict[str, Any] = {}
        for name in names:
            try:
                data[name] = copy.deepcopy(getattr(self, name))
            except Exception:  # noqa: BLE001
                data[name] = getattr(self, name)
        return data, set(self._sessions), len(self.traces), len(self.receipts)

    def _discard_replay_evidence(self, snapshot: tuple[dict[str, Any], set[str], int, int]) -> None:
        data, old_session_keys, trace_count, receipt_count = snapshot
        try:
            for trace in self.traces[trace_count:]:
                if isinstance(trace.action, dict):
                    trace.action["replay_discarded"] = True
            replay_receipts = self.receipts[receipt_count:]
            del self.receipts[receipt_count:]
            for receipt in replay_receipts:
                if isinstance(receipt, dict):
                    receipt["not_evidence"] = True
                    receipt["evidence_status"] = "discarded_not_evidence"
                    receipt["discard_reason"] = "failed plan replay"
                    self.discarded_receipts.append(receipt)
            for key in list(self._sessions):
                if key not in old_session_keys:
                    self._close_session_list([(key, self._sessions.pop(key))])
        finally:
            # Restoration is mandatory even if browser-session cleanup itself fails.  In particular
            # forced shapes/resolved params from discarded replay actions must never leak into fallback.
            for name, value in data.items():
                setattr(self, name, value)

    def _attempt_plan_replay(self, tracker: BudgetTracker, started: float,
                             *, action_policy: Callable[[CompassAction], str | None] | None = None) -> CompassResult | None:
        key = self._plan_reuse_key
        if key is None:
            return None
        try:
            record = plan_cache.load(key, trust_domain=self._plan_trust_domain)
        except Exception:  # noqa: BLE001 - reuse lookup must never block ordinary planning
            return None
        if record is None or record.get("status") != "active":
            return None
        parts = self._valid_cached_plan(record)
        if parts is None:
            self._plan_reuse_status = "fallback"
            self._plan_reuse_fallback_reason = "cached plan record is malformed"
            plan_cache.mark_stale(key, self._plan_reuse_fallback_reason, trust_domain=self._plan_trust_domain)
            return None
        _actions, _finish, saved_versions = parts
        try:
            current_versions = self._current_map_versions(set(saved_versions))
        except Exception:  # noqa: BLE001 - cannot prove freshness, so do not replay and do not punish the record
            return None
        if current_versions != saved_versions:
            changed = sorted(host for host in saved_versions if current_versions.get(host) != saved_versions.get(host))
            reason = "map version changed for " + ", ".join(changed or sorted(saved_versions))
            self._plan_reuse_status = "fallback"
            self._plan_reuse_fallback_reason = reason
            plan_cache.mark_stale(key, reason, trust_domain=self._plan_trust_domain)
            return None

        self._plan_reuse_attempted = True
        evidence_snapshot = self._replay_evidence_snapshot()
        try:
            terminal = self._execute_replayed_plan(record, tracker, action_policy=action_policy)
        except DeadlineExceeded:
            self._discard_replay_evidence(evidence_snapshot)
            self._plan_reuse_status = "interrupted"
            raise
        except Exception as e:  # noqa: BLE001 - a failed replay falls back unless it already caused a write
            self._discard_replay_evidence(evidence_snapshot)
            reason = str(e)[:500] or type(e).__name__
            receipt = getattr(e, "receipt", {}) if isinstance(e, PlanReplayError) else {}
            spec = getattr(e, "spec", None) if isinstance(e, PlanReplayError) else None
            if spec is not None and self._receipt_replay_write_or_audit_unsafe(receipt):
                # The supposedly replayed read wrote, or its audit cannot prove that it did not. Its output
                # is discarded, the physical operation is blocked forever in this run, and ordinary planning
                # must not dispatch the same operation again.
                self._unsafe_replay_operation_keys.add(self._unsafe_operation_key(spec))
                read_key = self._read_dedupe_key(spec)
                if read_key:
                    self._read_failure_fingerprints.add(read_key)
                fingerprint = self._mutation_fingerprint(spec)
                if fingerprint:
                    self._mutation_failure_fingerprints.add(fingerprint)
                self._plan_reuse_status = "failed"
                self._plan_reuse_fallback_reason = reason
                try:
                    plan_cache.mark_stale(key, reason, trust_domain=self._plan_trust_domain)
                except Exception:  # noqa: BLE001
                    pass
                return self._make_result(
                    status="failed", result=None,
                    reason="plan replay observed an unexpected write side effect; run stopped: " + reason,
                    latency_s=time.perf_counter() - started,
                )
            self._plan_reuse_status = "fallback"
            self._plan_reuse_fallback_reason = reason
            if getattr(e, "cache_invalid", True):
                try:
                    plan_cache.mark_stale(key, reason, trust_domain=self._plan_trust_domain)
                except Exception:  # noqa: BLE001
                    pass
            return None
        terminal.latency_s = time.perf_counter() - started
        self._plan_reuse_status = "hit"
        self._plan_reuse_hit = True
        try:
            saved_calls = int(record.get("planner_calls") or 0)
        except (TypeError, ValueError):
            saved_calls = 0
        self._plan_reuse_planner_calls_saved = max(0, saved_calls - self.planner_calls)
        terminal.metadata["plan_reuse"] = self._plan_reuse_status
        terminal.metadata["plan_reuse_enabled"] = bool(self._plan_reuse_enabled)
        terminal.metadata["plan_reuse_planner_calls_saved"] = int(self._plan_reuse_planner_calls_saved)
        terminal.metadata["planner_calls_saved"] = int(self._plan_reuse_planner_calls_saved)
        return terminal

    def _sync_deadline(self) -> None:
        if self._budget_tracker is not None:
            self._deadline = self._budget_tracker.deadline

    def _timeout_reason(self) -> str:
        if self._budget_tracker is not None:
            return f"time budget exhausted ({self._budget_tracker.deadline_offset_s:.3f}s)"
        return f"time budget exhausted ({self._run_max_time_s:.3f}s)"

    def _time_expired(self) -> bool:
        if self._budget_tracker is not None:
            self._sync_deadline()
            return self._budget_tracker.time_expired()
        return self._deadline is not None and time.monotonic() >= self._deadline

    def _require_time(self, what: str) -> float:
        """Return seconds remaining on the current adaptive run deadline, or raise once expired."""
        if self._budget_tracker is not None:
            self._sync_deadline()
            remaining = self._budget_tracker.deadline - self._budget_tracker.clock()
        elif self._deadline is not None:
            remaining = self._deadline - time.monotonic()
        else:
            return float("inf")
        if remaining <= 0:
            raise DeadlineExceeded(f"{self._timeout_reason()} before/during {what}")
        return remaining

    def _submit_tracked(self, fn: Callable[[], Any], what: str, spec: StepSpec | None = None) -> Future:
        """Start one blocking worker call; it stays tracked until its result is consumed."""
        if not self._accepting:
            raise DeadlineExceeded(f"{self._timeout_reason()}; not accepting new work ({what})")
        self._require_time(what)
        if self._pool is None:
            self._pool = ThreadPoolExecutor(max_workers=self.max_parallel, thread_name_prefix="atlas-compass")
        future = self._pool.submit(fn)
        self._inflight[future] = {"what": what, "spec": spec, "t0": time.perf_counter()}
        if isinstance(spec, StepSpec):
            self._leaf_started = True
        return future

    def _settle(self, future: Future) -> None:
        self._inflight.pop(future, None)

    def _call_with_deadline(self, fn: Callable[[], Any], what: str, spec: StepSpec | None = None) -> Any:
        """Wait for one tracked blocking operation only until the run deadline.

        Python cannot kill a running thread. On timeout the future stays tracked; ``run`` then stops
        accepting work, closes sessions and joins it before returning (see ``run``).
        """
        remaining = self._require_time(what)
        future = self._submit_tracked(fn, what, spec)
        try:
            value = future.result(timeout=remaining)
        except FutureTimeoutError as e:
            raise DeadlineExceeded(f"{self._timeout_reason()} while waiting for {what}") from e
        except BaseException:
            self._settle(future)
            raise
        self._settle(future)
        return value

    def _stop_and_join_workers(self) -> int:
        """Stop new work, close sessions, then join every in-flight worker under a hard grace cap.

        Late leaf receipts are recorded in ``self.late_receipts`` (never as evidence). Returns the
        number of workers still running when the grace cap expired.
        """
        self._accepting = False
        if self._cleanup_deadline is None:
            self._cleanup_deadline = time.monotonic() + self.late_join_grace_s
        grace_deadline = self._cleanup_deadline
        sessions = list(self._sessions.items())
        self._sessions.clear()
        # Closing a busy session can block on its page; do it beside the join, under the same cap.
        closer = threading.Thread(target=self._close_session_list, args=(sessions,),
                                  name="atlas-compass-close", daemon=True)
        closer.start()
        unjoined = 0
        for future, info in list(self._inflight.items()):
            if future.cancel():
                self._settle(future)  # never started: nothing ran, nothing to record
                continue
            try:
                value = future.result(timeout=max(0.0, grace_deadline - time.monotonic()))
                error = None
            except FutureTimeoutError:
                unjoined += 1
                self.errors.append(f"worker for {info['what']} still running after the late-join grace cap")
                continue
            except Exception as e:  # noqa: BLE001 - a late failure is still recorded
                value, error, call_exception = None, f"{type(e).__name__}: {str(e)[:240]}", e
            else:
                call_exception = None
            self._settle(future)
            self._record_late(info, value, error, call_exception=call_exception)
        closer.join(timeout=max(0.0, grace_deadline - time.monotonic()))
        if closer.is_alive():
            self.errors.append("session close still running after the late-join grace cap")
        return unjoined

    def _record_late(self, info: dict[str, Any], value: Any, error: str | None,
                     call_exception: BaseException | None = None) -> None:
        spec = info.get("spec")
        if not isinstance(spec, StepSpec):
            self.errors.append(f"{info['what']} finished after the deadline; result discarded"
                               + (f" ({error})" if error else ""))
            return
        latency = time.perf_counter() - info["t0"]
        receipt = None
        raw_receipt = self._raw_receipt_snapshot(value) if error is None else None
        if error is None:
            try:
                receipt = normalize_receipt(value, spec)
            except Exception as e:  # noqa: BLE001
                error = f"invalid leaf receipt: {type(e).__name__}: {e}"
        if receipt is None:
            attempts = 0
            usd_settled = 0.0
            usd_reserved = 0.0
            if call_exception is not None:
                try:
                    attempts = max(0, int(getattr(call_exception, "attempts", 0) or 0))
                except (TypeError, ValueError):
                    attempts = 0
                try:
                    usd_settled = max(0.0, float(getattr(call_exception, "usd_settled", 0.0) or 0.0))
                    usd_reserved = max(0.0, float(getattr(call_exception, "usd_reserved", 0.0) or 0.0))
                except (TypeError, ValueError):
                    usd_settled = usd_reserved = 0.0
            not_dispatched = bool(call_exception is not None and getattr(call_exception, "atlas_not_dispatched", False))
            evidence = ({"not_dispatched": True, "requests": [], "infra_error": True,
                         "infra_kind": str(getattr(call_exception, "atlas_infra_kind", "model_call_before_dispatch"))}
                        if not_dispatched else {"requests_lost": True})  # otherwise the leaf ran; its log is gone
            if usd_reserved:
                evidence["usd_held"] = usd_reserved
            raw_receipt = {
                "task_id": spec.id, "site": spec.site or "", "task_kind": spec.task_kind,
                "effect_class": spec.effect_class, "status": "failed", "verified": False,
                "output": None, "output_type": "none", "final_url": spec.start_url,
                "session_id": spec.session_id, "errors": [error or "failed"],
                "llm_calls": float(attempts), "usd": usd_settled,
                "evidence": copy.deepcopy(evidence),
            }
            receipt = ExecutionReceipt(task_id=spec.id, site=spec.site or "", task_kind=spec.task_kind,
                                       effect_class=spec.effect_class, status="failed", verified=False,
                                       output=None, output_type="none", final_url=spec.start_url,
                                       session_id=spec.session_id, latency_s=latency, errors=[error or "failed"],
                                       llm_calls=float(attempts), usd=usd_settled, evidence=evidence)
        pseudo = CompassAction(type="run_step", id=spec.id, task=spec.task, site=spec.site,
                               task_kind=spec.task_kind, effect_class=spec.effect_class)
        audit_clean, audit_reason = self._audit_leaf_raw_receipt(raw_receipt, pseudo, spec)
        audit_record = self._record_leaf_attempt_audit(pseudo, spec, receipt, raw_receipt, audit_clean, audit_reason)
        public = receipt_public_dict(receipt)
        public["late"] = True
        public["readonly_audit"] = {"clean": audit_clean, "reason": audit_reason, "attempt": audit_record["attempt"]}
        self.late_receipts.append(public)
        self.leaf_llm_calls += float(receipt.llm_calls or 0.0)
        self.leaf_usd += float(receipt.usd or 0.0)
        self.leaf_usd_held += receipt_usd_held(receipt)

    def _shutdown_pool(self, *, wait: bool) -> None:
        if self._pool is not None:
            self._pool.shutdown(wait=wait, cancel_futures=True)
            self._pool = None

    # ------------------------------------------------------------------ planner

    @staticmethod
    def _planner_error_is_timeout(error: Exception) -> bool:
        error_name = type(error).__name__.casefold()
        return (
            isinstance(error, (llm.CallTimedOut, providers._CliTimedOut))
            or "calltimedout" in error_name
            or "clitimedout" in error_name
        )

    @classmethod
    def _planner_exception_attempts(cls, error: Exception) -> int:
        """Physical provider attempts represented by a failed planner invocation.

        Post-launch timeouts are always at least one physical attempt, even when the provider
        exception omitted or zero-filled its attempts field. Pre-send failures may legitimately be zero.
        """
        timeout = cls._planner_error_is_timeout(error)
        try:
            raw = int(getattr(error, "attempts", 1 if timeout else 0) or (1 if timeout else 0))
        except (TypeError, ValueError):
            raw = 1 if timeout else 0
        return max(1 if timeout else 0, raw)

    def _planner_retry_allowed(self, error: Exception, diag: Any, spec: GoalSpec) -> bool:
        if isinstance(error, (llm.BudgetExceeded, llm.NotSubscription, providers.ToolUseDetected)):
            return False
        # Provider-owned audit metadata is authoritative: a post-launch CLI timeout whose output was
        # not fully audited can never be silently retried, whatever the timeout classifier says.
        if getattr(error, "unaudited", False) or getattr(error, "retryable", None) is False:
            return False
        message = str(error).casefold()
        nonretryable = (
            "not logged in", "not authenticated", "authentication required", "authentication failed",
            "auth required", "please log in", "login required", "unauthorized", "http 401", " 401",
            "rate limit", "rate-limit", "rate_limit", "rate_limited", "ratelimit", "too many requests",
            "http 429", " 429", "quota", "resource exhausted", "resource_exhausted", "usage limit",
        )
        if any(term in message for term in nonretryable):
            return False
        if not self._planner_error_is_timeout(error):
            return False
        if not getattr(diag, "auto_retry_readonly", False) or self._planner_retries_used >= 1:
            return False
        # In the absence of a separate planner-call knob, sanity_max_turns is also the physical
        # provider-call ceiling. A retry is new physical provider work, not a free part of the turn.
        if self._planner_attempts >= spec.sanity_max_turns:
            return False
        try:
            remaining = self._require_time("planner retry")
        except DeadlineExceeded:
            return False
        return remaining >= 45.0

    def _validated_incoming_action(self, raw: dict[str, Any], *, batch_actions: list[CompassAction]) -> CompassAction:
        """Normalize one action and enforce Compass's cross-run unique-id rule.

        A failed finish may be retried under the same id (the bounded repair path); every other
        duplicate is rejected before execution.
        """
        action = CompassAction.from_dict(raw)
        for dep in self._reference_dependencies(action):
            if dep != action.id and dep not in action.depends_on:
                action.depends_on.append(dep)
        if not action.id:
            action.id = self._fresh_action_id(action.type)
        existing = self.values.get(action.id)
        finish_repair_retry = (
            action.type == "finish" and isinstance(existing, dict)
            and existing.get("type") == "finish" and existing.get("status") != "ok"
        )
        if (((action.id in self._used_action_ids or action.id in self.values) and not finish_repair_retry)
                or any(a.id == action.id for a in batch_actions)):
            raise ValueError(
                f"duplicate action id {action.id!r} (every new action must use a fresh id not used in earlier turns)"
            )
        return action

    def _plan(self, spec: GoalSpec) -> list[CompassAction]:
        if self._planner_attempts >= spec.sanity_max_turns:
            raise PlannerCallBudgetExceeded(
                f"planner physical call budget exhausted ({self._planner_attempts}/{spec.sanity_max_turns})"
            )
        prompt = self._planner_prompt(spec)
        remaining = self._require_time("planner call")
        timeout_s = max(0.001, min(self.planner_timeout_s, remaining))
        remaining_attempts = max(1, int(spec.sanity_max_turns) - int(self._planner_attempts))
        call_kwargs = {}
        if _callable_accepts_kwarg(self.complete, "max_attempts"):
            call_kwargs["max_attempts"] = remaining_attempts
        try:
            response = self.complete(self.compass_model, PLANNER_SYSTEM, prompt, json_schema=None,
                                     timeout_s=timeout_s, **call_kwargs)
        except Exception as e:
            # A failed call may still have sent (and been billed for) attempts: count them before giving up.
            # Settled dollars and still-unreconciled reservations are different kinds of usage; never blend them.
            sent = self._planner_exception_attempts(e)
            self.planner_calls += sent
            self._planner_attempts += sent
            self.planner_usd += float(getattr(e, "usd_settled", 0.0) or 0.0)
            self.planner_usd_held += float(getattr(e, "usd_reserved", 0.0) or 0.0)
            if self._time_expired():
                raise DeadlineExceeded(f"{self._timeout_reason()} during planner call") from e
            diag = diagnostics.diagnose_planner_error(e)
            if self._planner_retry_allowed(e, diag, spec):
                self._planner_retries_used += 1
                return self._plan(spec)
            raise
        text, obj, meta = _response_parts(response)
        # Account for the call before the deadline check, so a late answer is never left out of the telemetry.
        # ``attempts`` includes retries that may have reached the provider behind one successful response.
        try:
            successful_attempts = max(1, int(meta.get("attempts") or 1))
        except (TypeError, ValueError):
            successful_attempts = 1
        self.planner_calls += successful_attempts
        self._planner_attempts += successful_attempts
        try:
            if meta.get("usd") is None:
                self.usd_unknown_calls += 1  # subscription route whose billing could not be verified
            self.planner_usd += float(meta.get("usd") or 0.0)
            self.planner_usd_held += float(meta.get("usd_held") or 0.0)
            self.planner_latency_s += float(meta.get("latency_s") or 0.0)
        except (TypeError, ValueError):
            pass
        if meta:
            self.provider_responses.append(meta)
        self._require_time("planner call")
        if obj is None:
            raise PlannerError(f"planner returned no JSON object: {text[:240]!r}")
        raw_actions = self._extract_action_objects(obj)
        actions: list[CompassAction] = []
        errs: list[str] = []
        for i, raw in enumerate(raw_actions):
            try:
                actions.append(self._validated_incoming_action(raw, batch_actions=actions))
            except ValueError as e:
                errs.append(f"action {i}: {e}")
        if errs:
            raise PlannerError("invalid planner actions: " + "; ".join(errs))
        if not actions:
            raise PlannerError("planner returned an empty action list")
        self._used_action_ids.update(action.id for action in actions)
        return actions

    def _reference_dependencies(self, action: CompassAction) -> list[str]:
        """Action ids referenced by templated fields; references imply data dependencies."""
        deps: list[str] = []

        def scan(value: Any) -> None:
            if isinstance(value, dict):
                if isinstance(value.get("$ref"), str):
                    token = value["$ref"].strip().lstrip("@")
                    if token:
                        deps.append(token.split(".", 1)[0])
                for v in value.values():
                    scan(v)
                return
            if isinstance(value, list):
                for v in value:
                    scan(v)
                return
            if not isinstance(value, str):
                return
            exact = _REF_EXACT_RE.match(value.strip())
            if exact:
                deps.append(exact.group(1).split(".", 1)[0])
            for match in _REF_TEMPLATE_RE.finditer(value):
                deps.append(match.group(1).split(".", 1)[0])

        for value in (action.host, action.site, action.start_url, action.task, action.output_schema,
                      action.postcondition, action.inputs, action.params, action.action_id, action.result):
            scan(value)
        out: list[str] = []
        for dep in deps:
            if dep and dep not in out:
                out.append(dep)
        return out

    def _extract_action_objects(self, obj: Any) -> list[dict[str, Any]]:
        if isinstance(obj, list):
            return obj
        if not isinstance(obj, dict):
            raise PlannerError(f"planner JSON must be an object or action list, got {type(obj).__name__}")
        actions = obj.get("actions")
        if isinstance(actions, list):
            return actions
        one = obj.get("action")
        if isinstance(one, dict):
            return [one]
        if "type" in obj or "do" in obj:
            return [obj]
        raise PlannerError("planner JSON has no 'actions' list or 'action' object")

    @staticmethod
    def _declared_schema_keys(output_schema: dict[str, Any] | None) -> set[str]:
        if not isinstance(output_schema, dict):
            return set()
        keys = {str(key) for key in output_schema.get("fields") or [] if isinstance(key, str)}
        field_types = output_schema.get("field_types")
        if isinstance(field_types, dict):
            keys.update(str(key) for key in field_types if isinstance(key, str))
        return keys

    def _leaf_required_key_hits(self, spec: StepSpec, output: Any) -> set[str]:
        required = required_output_keys(self._goal_text)
        if not required:
            return set()
        candidates = set(_coverage_field_entries(output)) | self._declared_schema_keys(spec.output_schema)
        return _required_key_hits(required, candidates)

    def _record_covers_required_key(self, action_id: str, rec: dict[str, Any], key: str) -> bool:
        if rec.get("status") != "ok":
            return False
        typ = rec.get("type")
        if typ in LEAF_ACTION_TYPES and rec.get("verified") is True:
            if key in self._required_leaf_coverage.get(action_id, set()):
                return True
        elif typ == "compute" and rec.get("grounded") is True:
            if _normalized_field_key(action_id) == _normalized_field_key(key):
                return True
        else:
            return False
        return key in _required_key_hits([key], set(_coverage_field_entries(rec.get("output"))))

    def _covered_required_output_keys(self, required: list[str] | None = None) -> set[str]:
        required = required if required is not None else required_output_keys(self._goal_text)
        return {
            key for key in required
            if any(self._record_covers_required_key(action_id, rec, key) for action_id, rec in self.values.items())
        }

    def _required_output_coverage(self) -> list[dict[str, Any]]:
        rows = []
        for key in required_output_keys(self._goal_text):
            evidence_ids = [
                action_id for action_id, rec in self.values.items()
                if self._record_covers_required_key(action_id, rec, key)
            ]
            rows.append({
                "key": key,
                "covered": bool(evidence_ids),
                "evidence_ids": evidence_ids[-4:],
            })
        return rows

    @staticmethod
    def _valid_blocked_host(value: Any) -> str | None:
        if not isinstance(value, str):
            return None
        text = value.strip()
        if not text or len(text) > 253 or "://" in text or "/" in text or "@" in text or auth.SEP in text:
            return None
        try:
            return canonical_site(text)
        except ValueError:
            return None

    def _blocked_hosts_bounded(self) -> list[str]:
        out: list[str] = []
        for value in sorted(self._blocked_hosts):
            host = self._valid_blocked_host(value)
            if host and host not in out:
                out.append(host)
            if len(out) >= _MAX_BLOCKED_HOSTS:
                break
        return out

    @staticmethod
    def _receipt_external_block_cause(receipt: dict[str, Any]) -> str | None:
        """Typed external-block cause carried by one leaf receipt, or None for an internal outcome."""
        if not isinstance(receipt, dict):
            return None
        status = str(receipt.get("status") or "").strip().casefold()
        raw = receipt.get("raw_contract") if isinstance(receipt.get("raw_contract"), dict) else {}
        external_values = [receipt.get("external"), raw.get("external")]
        external_text = next(
            (str(value).strip() for value in external_values if isinstance(value, str) and value.strip()),
            None,
        )
        if status == "external":
            if external_text:
                return external_text
            for error in receipt.get("errors") or []:
                if isinstance(error, str) and error.strip():
                    return error.strip()
            return "external"
        if external_text:
            return external_text
        if receipt.get("external") is True or raw.get("external") is True:
            return "external"
        return None

    def _all_attempts_externally_blocked(self) -> tuple[bool, str | None]:
        """Whether every dispatched leaf attempt was externally blocked and none produced evidence."""
        if not self._blocked_hosts_bounded() or not self.receipts:
            return False, None
        if any(not isinstance(receipt, dict) for receipt in self.receipts):
            return False, None
        causes: list[str] = []
        for receipt in self.receipts:
            if receipt.get("ok") is True:
                return False, None
            cause = self._receipt_external_block_cause(receipt)
            if cause is None:
                return False, None
            causes.append(cause)
        if not causes:
            return False, None
        reason = next((cause for cause in causes if cause != "external"), causes[0])
        return True, _clip_text(reason, 500)

    @staticmethod
    def _compact_inspect_site_output(output: Any) -> Any:
        """Compact an inspect_site report for the planner prompt so rich warm catalogs never trigger amnesia."""
        if not isinstance(output, dict):
            return _shrink(output)
        compact: dict[str, Any] = {}
        for key in ("host", "base_url", "mapped", "map_version", "stale", "stale_reason",
                    "auth_state", "error", "page_count", "template_count", "shape_count"):
            if key in output and output[key] is not None:
                compact[key] = output[key]
        templates = output.get("templates")
        if isinstance(templates, list):
            compact["templates"] = [
                {k: t[k] for k in ("id", "name", "purpose", "patterns", "url_params") if isinstance(t, dict) and k in t}
                for t in templates[:10]
            ]
            if len(templates) > 10:
                compact["templates_truncated"] = len(templates) - 10
        actions = output.get("actions")
        if isinstance(actions, list):
            cards = []
            for act in actions:
                if not isinstance(act, dict):
                    continue
                if act.get("callable") is False:
                    continue
                card: dict[str, Any] = {}
                for k in ("action_id", "shape", "when_to_use", "task_kind", "effect_class",
                          "callable", "verified", "uses", "call_example"):
                    if k in act and act[k] is not None:
                        card[k] = _clip_text(act[k], 180) if isinstance(act[k], str) else act[k]
                params = act.get("params")
                if isinstance(params, dict):
                    card["params"] = {
                        str(pk): {
                            sk: pv[sk]
                            for sk in ("type", "example", "parameterisable")
                            if isinstance(pv, dict) and sk in pv
                        }
                        for pk, pv in list(params.items())[:8]
                    }
                cards.append(card)
            compact["callable_action_count"] = len(cards)
            compact["actions"] = cards[:12]
            if len(cards) > 12:
                compact["actions_truncated"] = len(cards) - 12
        return _shrink(compact, max_items=16, max_chars=240)

    @staticmethod
    def _serialize_planner_context(ctx: dict[str, Any]) -> str:
        """Serialize planner context under a hard size ceiling, preserving newest evidence first."""
        observations = list(ctx.get("observations_newest_last") or [])
        facts = list(ctx.get("already_verified_facts") or [])
        for obs_count in (len(observations), 20, 12, 8, 4, 2, 1):
            if obs_count > len(observations) or obs_count == 0:
                continue
            for fact_count in (len(facts), 8, 4, 2, 1, 0):
                if fact_count > len(facts):
                    continue
                candidate = copy.deepcopy(ctx)
                candidate["observations_newest_last"] = observations[-obs_count:]
                candidate["already_verified_facts"] = facts[-fact_count:] if fact_count else []
                if obs_count != len(observations) or fact_count != len(facts):
                    candidate["context_truncated"] = True
                payload = json.dumps(candidate, ensure_ascii=False, indent=1)
                if len(payload) <= _PLANNER_CONTEXT_MAX_CHARS:
                    return payload
        # Never wipe observations to [] when individual observations are oversized: shrink each entry instead
        # so the planner always sees which actions/inspect_site calls already ran and their statuses.
        if observations:
            for compact_obs in (
                [{**{k: row.get(k) for k in ("id", "type", "status", "host") if row.get(k) is not None},
                  "output": _shrink(row.get("output"), max_items=4, max_chars=140),
                  **({"error": _clip_text(row.get("error"), 240)} if row.get("error") else {})}
                 for row in observations[-6:]],
                [{**{k: row.get(k) for k in ("id", "type", "status", "host") if row.get(k) is not None},
                  "output_truncated": True,
                  **({"error": _clip_text(row.get("error"), 180)} if row.get("error") else {})}
                 for row in observations[-8:]],
            ):
                candidate = copy.deepcopy(ctx)
                candidate["observations_newest_last"] = compact_obs
                candidate["already_verified_facts"] = facts[-4:] if facts else []
                candidate["context_truncated"] = True
                payload = json.dumps(candidate, ensure_ascii=False, indent=1)
                if len(payload) <= _PLANNER_CONTEXT_MAX_CHARS:
                    return payload
        for fact_count in (len(facts), 4, 1, 0):
            if fact_count > len(facts):
                continue
            candidate = copy.deepcopy(ctx)
            candidate["observations_newest_last"] = []
            candidate["already_verified_facts"] = facts[-fact_count:] if fact_count else []
            candidate["context_truncated"] = True
            payload = json.dumps(candidate, ensure_ascii=False, indent=1)
            if len(payload) <= _PLANNER_CONTEXT_MAX_CHARS:
                return payload
        for goal_limit in (1200, 400, 120, 0):
            fallback = {
                "goal": str(ctx.get("goal") or "")[:goal_limit],
                "commit_approved": bool(ctx.get("commit_approved")),
                "budgets": ctx.get("budgets") or {},
                "required_output_coverage": ctx.get("required_output_coverage") or [],
                "all_required_output_fields_covered": bool(ctx.get("all_required_output_fields_covered")),
                "already_verified_facts": [],
                "observations_newest_last": [],
                "blocked_hosts": list(ctx.get("blocked_hosts") or [])[:_MAX_BLOCKED_HOSTS],
                "planner_errors_to_correct": list(ctx.get("planner_errors_to_correct") or [])[-2:],
                "context_truncated": True,
            }
            payload = json.dumps(fallback, ensure_ascii=False, indent=1)
            if len(payload) <= _PLANNER_CONTEXT_MAX_CHARS:
                return payload
        return json.dumps({"context_truncated": True, "observations_newest_last": [], "already_verified_facts": []})

    def _planner_prompt(self, spec: GoalSpec) -> str:
        observations = []
        for trace in self.traces[-30:]:
            if isinstance(trace.action, dict) and trace.action.get("replay_discarded"):
                continue
            out_view = (
                self._compact_inspect_site_output(trace.output)
                if trace.action_type == "inspect_site"
                else _shrink(trace.output)
            )
            row = {
                "id": trace.action_id,
                "type": trace.action_type,
                "status": trace.status,
                "host": trace.host,
                "output": out_view,
                # This is the leaf/provider reason verbatim apart from explicit truncation.
                "error": _clip_text(trace.error, 1000),
            }
            if trace.reused:
                row["reused_verified_output"] = True
            if trace.diagnostic:
                row["diagnostic"] = _shrink(trace.diagnostic, max_items=12, max_chars=500)
            if trace.receipt:
                row["receipt"] = {
                    "ok": trace.receipt.get("ok"),
                    "status": trace.receipt.get("status"),
                    "verified": trace.receipt.get("verified"),
                    "final_url": _clip_text(trace.receipt.get("final_url"), _PLANNER_FINAL_URL_MAX_CHARS),
                    "errors": [_clip_text(e, 900) for e in (trace.receipt.get("errors") or [])[:2]],
                    "script_actions": trace.receipt.get("script_actions") or [],
                }
            observations.append(row)

        verified_facts = []
        for action_id, rec in self.values.items():
            if len(verified_facts) >= 14:
                break
            if rec.get("type") in LEAF_ACTION_TYPES and rec.get("status") == "ok" and rec.get("verified") is True:
                kind = "leaf"
            elif rec.get("type") == "compute" and rec.get("status") == "ok" and rec.get("grounded") is True:
                kind = "compute"
            else:
                continue
            verified_facts.append({
                "id": action_id,
                "kind": kind,
                "host": rec.get("host"),
                "final_url": _clip_text(rec.get("final_url"), _PLANNER_FINAL_URL_MAX_CHARS),
                "output_type": type(rec.get("output")).__name__,
                "shape": _describe_output_shape(rec.get("output")),
                "output": _shrink(rec.get("output"), max_items=10, max_chars=320),
            })

        coverage = self._required_output_coverage()
        ctx = {
            "goal": spec.goal,
            "commit_approved": bool(spec.commit_approved),
            "budgets": {"no_progress_turns": spec.no_progress_turns, "max_time_s": spec.max_time_s,
                        "sanity_max_turns": spec.sanity_max_turns, "sanity_max_actions": spec.sanity_max_actions},
            "required_output_coverage": coverage,
            "all_required_output_fields_covered": bool(coverage) and all(row["covered"] for row in coverage),
            "already_verified_facts": verified_facts,
            "observations_newest_last": observations,
            "blocked_hosts": self._blocked_hosts_bounded(),
            "sessions": {label: sid for label, (_handle, sid) in list(self._sessions.items())[:20]},
            "write_locks": {
                key: ("verified reread seen; writes may resume next planning turn" if lock.get("reread_verified")
                      else "writes locked until a verified action-free read-only reread and a new planning turn")
                for key, lock in self._write_locks.items()
            },
            "planner_errors_to_correct": self._planner_parse_errors[-4:],
        }
        return self._serialize_planner_context(ctx)

    def _diagnostic_host(self, host: Any) -> str | None:
        if host is None:
            return None
        text = str(host).strip()
        if not text:
            return None
        if auth.SEP in text:
            text = auth.split(text)[0]
        try:
            return canonical_site(text)
        except ValueError:
            return normalize_host(text)

    def _note_diagnostic(self, diag: Any, host: Any = None) -> dict[str, Any]:
        self._diagnostic_counts[diag.failure_class] = self._diagnostic_counts.get(diag.failure_class, 0) + 1
        if getattr(diag, "fast_fail_external", False):
            normalized = self._valid_blocked_host(self._diagnostic_host(host))
            if normalized and len(self._blocked_hosts) < _MAX_BLOCKED_HOSTS:
                self._blocked_hosts.add(normalized)
        return diagnostics.format_diagnostic_for_planner(diag)

    def _diagnose_action_failure(self, action: CompassAction, error: str | None, *,
                                 receipt: dict[str, Any] | None = None,
                                 raw_receipt: dict[str, Any] | None = None,
                                 effect_class: str | None = None,
                                 task_kind: str | None = None,
                                 host: str | None = None) -> tuple[dict[str, Any], Any]:
        action_id = action.action_id
        if action.type == "call_action":
            action_id = self._resolved_call_action_ids.get(action.id) or action.action_id
        kwargs = {
            "receipt": receipt,
            "effect_class": effect_class or action.effect_class or "read_only",
            "task_kind": task_kind or action.task_kind or "extract_value",
            "action_id": action_id,
            "host": host or action.host or action.site,
        }
        try:
            if "raw_receipt" in inspect.signature(diagnostics.diagnose_action_failure).parameters:
                kwargs["raw_receipt"] = raw_receipt
        except (TypeError, ValueError):
            kwargs["raw_receipt"] = raw_receipt
        diag = diagnostics.diagnose_action_failure(action.type, error, **kwargs)
        payload = self._note_diagnostic(diag, host or action.host or action.site)
        if diag.failure_class == "unparameterisable_action" and isinstance(action_id, str) and action_id.strip():
            self._unparameterisable_actions.add(
                (action_id.strip(), self._canonical_call_action_binding(action))
            )
        return payload, diag

    def _canonical_call_action_binding(self, action: CompassAction) -> str:
        params = self._call_action_resolved_params.get(action.id, action.params or {})
        return _canonical_json(params or {})

    def _failure_diagnostic(self, action: CompassAction, error: str | None, *,
                            receipt: dict[str, Any] | None = None,
                            raw_receipt: dict[str, Any] | None = None,
                            effect_class: str | None = None,
                            task_kind: str | None = None,
                            host: str | None = None) -> tuple[dict[str, Any] | None, Any]:
        if action.type not in {"run_step", "call_action", "create_action", "compute", "ensure_map"}:
            return None, None
        return self._diagnose_action_failure(action, error, receipt=receipt, raw_receipt=raw_receipt,
                                             effect_class=effect_class, task_kind=task_kind, host=host)

    def _record_diagnosed_failure(self, action: CompassAction, status: str = "failed", *,
                                  error: str | None = None, host: str | None = None,
                                  latency: float = 0.0,
                                  effect_class: str | None = None,
                                  task_kind: str | None = None,
                                  receipt: dict[str, Any] | None = None) -> Any:
        diagnostic, diag = self._failure_diagnostic(action, error, receipt=receipt, effect_class=effect_class,
                                                    task_kind=task_kind, host=host)
        self._record_simple_trace(action, status, error=error, host=host, latency=latency, diagnostic=diagnostic)
        return diag

    # ------------------------------------------------------------------ batch execution

    def _execute_batch(self, actions: list[CompassAction], tracker: BudgetTracker) -> CompassResult | None:
        terminal_actions = [a for a in actions if a.type in ("finish", "abstain", "request_approval")]
        work_actions = [a for a in actions if a.type not in ("finish", "abstain", "request_approval")]
        pending = list(work_actions)
        self._planner_batch_work_ids = {a.id for a in work_actions}
        self._planner_batch_has_terminal = bool(terminal_actions)

        while pending:
            self._require_time("action batch")
            ready, blocked = self._ready_actions(pending)
            if not ready:
                if blocked:
                    for action, why in blocked:
                        failed_compute = next(
                            (dep for dep in action.depends_on
                             if isinstance(self.values.get(dep), dict)
                             and self.values[dep].get("type") == "compute"
                             and self.values[dep].get("status") != "ok"),
                            None,
                        )
                        diagnostic = None
                        if failed_compute is not None:
                            diagnostic = self._note_diagnostic(
                                diagnostics.diagnose_compute_dependency_skip(action.type, action.id, failed_compute),
                                host=action.host or action.site,
                            )
                        self._record_simple_trace(action, "skipped", error=why, diagnostic=diagnostic)
                else:
                    for action in pending:
                        self._record_simple_trace(action, "skipped",
                                                  error="dependencies unresolved or cyclic: " + self._dependency_state(action))
                break
            self._execute_ready(ready, tracker)
            if self._approval_violation is not None:
                for action in pending:
                    if action not in ready:
                        self._record_simple_trace(action, "skipped", error="approval violation; write admission stopped")
                break
            done = {a.id for a in ready}
            skipped_or_not_done = []
            for a in pending:
                if a.id not in done:
                    skipped_or_not_done.append(a)
            pending = skipped_or_not_done

        if self._approval_violation is not None:
            return None
        for terminal in terminal_actions:
            self._require_time("terminal action")
            state = self._dependency_state(terminal)
            if state == "ready":
                return self._execute_terminal(terminal)
            reason = f"terminal dependencies not satisfied: {state}"
            if terminal.type == "finish":
                refused = self._finish_refusal(terminal, "finish " + reason, "resolution_error",
                                               has_ok_leaf=any(r.get("ok") is True and r.get("verified") is True for r in self.receipts))
                if refused is not None:
                    return refused
            else:
                self._record_simple_trace(terminal, "skipped", error=reason)
        return None

    def _ready_actions(self, pending: list[CompassAction]) -> tuple[list[CompassAction], list[tuple[CompassAction, str]]]:
        ready: list[CompassAction] = []
        blocked: list[tuple[CompassAction, str]] = []
        for action in pending:
            state = self._dependency_state(action)
            if state == "ready":
                ready.append(action)
            elif state.startswith("failed:"):
                blocked.append((action, state))
        # Actions whose dependencies simply have not run yet are neither ready nor terminally blocked.
        return ready, blocked

    def _dependency_state(self, action: CompassAction) -> str:
        missing = []
        failed = []
        for dep in action.depends_on:
            rec = self.values.get(dep)
            if rec is None:
                missing.append(dep)
            elif rec.get("status") != "ok":
                failed.append(f"{dep} ({rec.get('status')})")
        if failed:
            return "failed: dependency unsuccessful: " + ", ".join(failed)
        if missing:
            return "missing: " + ", ".join(missing)
        return "ready"

    def _execute_ready(self, ready: list[CompassAction], tracker: BudgetTracker,
                       *, allow_same_host_parallel: bool = False) -> dict[str, StepSpec]:
        prepared: dict[str, StepSpec] = {}
        parallel: list[tuple[CompassAction, StepSpec]] = []
        parallel_hosts: set[str] = set()
        sequential: list[CompassAction] = []

        for action in ready:
            if action.type in LEAF_ACTION_TYPES:
                spec, error = self._prepare_leaf_spec(action)
                if error:
                    self._record_diagnosed_failure(action, "failed", error=error,
                                                   host=action.host or action.site,
                                                   effect_class=action.effect_class,
                                                   task_kind=action.task_kind)
                    continue
                prepared[action.id] = spec
                host_key = normalize_host(spec.site or spec.start_url) or spec.site or ""
                if (spec.effect_class == "read_only" and not spec.session_id and host_key
                        and (allow_same_host_parallel or host_key not in parallel_hosts)):
                    parallel_hosts.add(host_key)
                    parallel.append((action, spec))
                else:
                    sequential.append((action, spec))
            else:
                sequential.append(action)

        # Sequential actions include sessioned/mutating writes, duplicate-host reads, and non-browser actions.
        for item in sequential:
            if self._approval_violation is not None:
                action = item[0] if isinstance(item, tuple) else item
                self._record_simple_trace(action, "skipped", error="approval violation; execution stopped")
                continue
            if isinstance(item, tuple):
                action, spec = item
                self._execute_prepared_run(action, spec, tracker)
            else:
                self._execute_non_run(item, tracker)

        for start in range(0, len(parallel), max(1, tracker.budgets.max_parallel)):
            chunk = parallel[start:start + tracker.budgets.max_parallel]
            if len(chunk) == 1:
                action, spec = chunk[0]
                self._execute_prepared_run(action, spec, tracker)
                continue
            runnable: list[tuple[CompassAction, StepSpec]] = []
            for action, spec in chunk:
                # Same admission gate as the sequential path: scope, auth state, effect, dedupe, budget.
                if self._admit_run(action, spec, tracker):
                    runnable.append((action, spec))
            if not runnable:
                continue
            self._run_parallel_chunk(runnable, tracker)
        return prepared

    def _run_parallel_chunk(self, runnable: list[tuple[CompassAction, StepSpec]], tracker: BudgetTracker) -> None:
        """Run independent read leaves concurrently, consuming each as soon as it completes.

        Each verified receipt earns its progress credit immediately, and the remaining wait is then
        recomputed from the extended deadline, so a sibling that finishes inside that credit counts.
        Receipts are taken in completion order; one that completed after the deadline in force at
        that point (credits from earlier completions included) is late: recorded, never evidence.
        """
        futures: dict[Future, tuple[CompassAction, StepSpec, float]] = {}
        finished_at: dict[Future, float] = {}
        lock = threading.Lock()

        def note_finish(fut: Future) -> None:
            with lock:
                finished_at.setdefault(fut, tracker.clock())

        for action, spec in runnable:
            fut = self._submit_tracked(lambda spec=spec: self._call_leaf(spec), f"leaf step {spec.id}", spec)
            futures[fut] = (action, spec, time.perf_counter())
            fut.add_done_callback(note_finish)
        pending = set(futures)
        while pending:
            remaining = self._require_time("parallel leaf steps")
            done, pending = wait(pending, timeout=remaining, return_when=FIRST_COMPLETED)
            with lock:
                ordered = sorted(done, key=lambda f: finished_at.get(f, tracker.clock()))
                stamps = {f: finished_at.get(f, tracker.clock()) for f in ordered}
            late = False
            for fut in ordered:
                action, spec, t0 = futures[fut]
                self._sync_deadline()
                if late or stamps[fut] > tracker.deadline:
                    late = True
                    info = self._inflight.get(fut) or {"what": f"leaf step {spec.id}", "spec": spec, "t0": t0}
                    value, error, exc = self._future_outcome(fut)
                    self._settle(fut)
                    self._record_late(info, value, error, call_exception=exc)
                    continue
                self._settle(fut)
                value, error, exc = self._future_outcome(fut)
                self._postprocess_leaf(action, spec, value, error, time.perf_counter() - t0, tracker=tracker,
                                       call_exception=exc)
            if late:
                # Any still-pending futures stay tracked; run() joins them and records late receipts.
                raise DeadlineExceeded(f"{self._timeout_reason()} while waiting for parallel leaf steps")

    @staticmethod
    def _future_outcome(fut: Future) -> tuple[Any, str | None, BaseException | None]:
        try:
            return fut.result(), None, None
        except Exception as e:  # noqa: BLE001 - leaf exceptions are receipt failures
            return None, f"{type(e).__name__}: {str(e)[:240]}", e

    def _consume_step(self, tracker: BudgetTracker) -> bool:
        self._require_time("step execution")
        if tracker.steps >= tracker.budgets.sanity_max_actions or tracker.time_expired():
            return False
        tracker.count_step()
        return True

    # ------------------------------------------------------------------ individual actions

    def _ensure_map_with_tracking(self, keyed_host: str, start_url: str | None, *, stale: bool) -> tuple[Any, dict[str, Any], float, bool]:
        """Call registry.ensure_map, pass an operator host envelope when supported, and remember physical mapping."""
        cache_tokens: set[int] = set()
        for cache_name in ("_ensure_cache", "_stale_refresh_cache"):
            cache = getattr(self.registry, cache_name, None)
            if isinstance(cache, dict):
                cache_tokens.update(id(cached) for cached in cache.values())
        kwargs: dict[str, Any] = {}
        try:
            params = inspect.signature(self.registry.ensure_map).parameters
            accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        except (TypeError, ValueError):
            params, accepts_kwargs = {}, False
        operator_hosts = self._active_operator_hosts()
        if operator_hosts is not None and (accepts_kwargs or "allowed_hosts" in params):
            kwargs["allowed_hosts"] = tuple(operator_hosts)
        t0 = time.monotonic()
        try:
            result = self.registry.ensure_map(keyed_host, start_url, stale=stale, **kwargs)
        finally:
            duration = time.monotonic() - t0
        m, info = result
        cache_hit = id(result) in cache_tokens or bool((info or {}).get("cached") or (info or {}).get("reused"))
        if not cache_hit:
            self._unaudited_physical_map = True
        return m, info or {}, duration, cache_hit

    def _execute_non_run(self, action: CompassAction, tracker: BudgetTracker) -> None:
        if not self._consume_step(tracker):
            self._record_simple_trace(action, "skipped", error="step budget exhausted before execution")
            return
        t0 = time.perf_counter()
        try:
            if action.type == "inspect_site":
                host = self._resolve_refs(action.host or action.site)
                if not host:
                    raise ResolutionError("inspect_site requires host")
                bare_host = canonical_site(str(host))
                auth_state = canonical_auth_state(action.auth_state)
                scope_payload = action.to_dict()
                scope_payload.update({"host": bare_host, "site": bare_host, "auth_state": auth_state})
                access_error = self._private_catalog_access_error(bare_host, auth_state)
                if access_error:
                    raise ResolutionError(access_error)
                scope_error = self._check_action_scope(scope_payload)
                if scope_error:
                    raise ResolutionError(scope_error)
                report = self.registry.inspect_site(auth.keyed(bare_host, auth_state), refresh=True)
                status = "failed" if report.error else "ok"
                self._record_value_trace(action, status=status, output=report.to_dict(), host=report.host,
                                         error=report.error, latency=time.perf_counter() - t0)
                return
            if action.type == "ensure_map":
                host = self._resolve_refs(action.host or action.site)
                if not host:
                    raise ResolutionError("ensure_map requires host")
                host = canonical_site(str(host))
                start_url = self._resolve_refs(action.start_url) if action.start_url else None
                if start_url is not None and not isinstance(start_url, str):
                    start_url = str(start_url)
                url_error = validate_start_url(start_url, str(host)) if start_url else None
                if url_error:
                    raise ResolutionError(url_error)
                auth_state = canonical_auth_state(action.auth_state)
                scope_payload = action.to_dict()
                scope_payload.update({"host": str(host), "site": str(host), "start_url": start_url,
                                      "auth_state": auth_state})
                operator_error = self._operator_payload_error(scope_payload)
                if operator_error:
                    raise ResolutionError(operator_error)
                scope_error = self._check_action_scope(scope_payload)
                if scope_error:
                    raise ResolutionError(scope_error)
                keyed_host = auth.keyed(str(host), auth_state)
                ensure_result = self._call_with_deadline(
                    lambda: self._ensure_map_with_tracking(keyed_host, start_url, stale=action.stale), "ensure_map")
                m, info, mapping_duration_s, cache_or_reuse_hit = ensure_result
                if m and info.get("mapped") is True and not cache_or_reuse_hit:
                    tracker.add_mapping_credit(mapping_duration_s)
                    self._sync_deadline()
                status = "ok" if m else ("external" if info.get("external") else "failed")
                error = info.get("external") or info.get("error")
                if m:
                    version = m.get("version") if isinstance(m, dict) else None
                    if version is None:
                        version = info.get("map_version")
                    try:
                        map_host = canonical_site(str(host))
                    except ValueError:
                        map_host = str(host)
                    pair = (map_host, version)
                    if pair not in self._successful_mappings:
                        self._successful_mappings.add(pair)
                        self._progress_counters["mapping"] += 1
                diagnostic = None
                if status != "ok":
                    diagnostic, _diag = self._failure_diagnostic(action, error, host=str(host))
                self._record_value_trace(action, status=status, output={"mapped": bool(m), **dict(info)},
                                         host=normalize_host(str(host)) or str(host), error=error,
                                         latency=time.perf_counter() - t0, diagnostic=diagnostic)
                return
            if action.type == "compute":
                try:
                    parsed_expression = ast.parse(action.expression or "", mode="eval")
                except SyntaxError as e:
                    raise ResolutionError(f"compute expression is invalid: {e}") from e
                if any(isinstance(node, ast.Slice) for node in ast.walk(parsed_expression)):
                    raise ResolutionError("compute slices are not supported; use first, where, or explicit indices")
                try:
                    inputs = self._resolve_refs(action.inputs)
                except ResolutionError as e:
                    raise ResolutionError(self._reference_error_detail(e)) from e
                if not isinstance(inputs, dict):
                    raise ResolutionError("compute inputs must resolve to an object")
                value = _evaluate_compute(action.expression or "", inputs)
                provenance, origin_shape = self._compute_provenance(action, inputs)
                origin_paths = self._flatten_origin_paths(origin_shape)
                grounded = _shape_grounded(provenance)
                if grounded:
                    key = _canonical_json(value)
                    if key not in self._grounded_compute_values:
                        self._grounded_compute_values.add(key)
                        self._progress_counters["compute"] += 1
                self._record_value_trace(action, status="ok", output=value, latency=time.perf_counter() - t0,
                                         grounded=grounded)
                self.values[action.id]["provenance"] = provenance
                self.values[action.id]["origin_shape"] = origin_shape
                self.values[action.id]["origin_paths"] = origin_paths
                return
            raise ResolutionError(f"unsupported non-run action {action.type!r}")
        except DeadlineExceeded:
            raise
        except (ResolutionError, ComputeError, ValueError, TypeError) as e:
            self._record_diagnosed_failure(action, "failed", error=str(e), latency=time.perf_counter() - t0,
                                           host=action.host or action.site)
        except Exception as e:  # noqa: BLE001 - inspection/mapping implementations are external boundaries
            self._record_diagnosed_failure(action, "failed", error=f"{type(e).__name__}: {str(e)[:240]}",
                                           latency=time.perf_counter() - t0,
                                           host=action.host or action.site)

    def _classified_effect(self, task: str, declared: str | None, task_kind: str) -> str:
        """The stronger of the irreversible-text classifier and the task-kind/lexical gate (never downgrades)."""
        rank = {"read_only": 0, "session_write": 1, "external_commit": 2}
        a = effective_effect_class(task, declared, task_kind)
        b = classify_effect(task, a or declared or "read_only")
        return max((a, b), key=lambda e: rank.get(e, 2))

    def _check_action_scope(self, action: dict[str, Any]) -> str | None:
        """Fail-closed caller-scope check for a leaf or mapping action.

        Writes may target only hosts named in the goal or granted by the caller. Reads may also
        target hosts reached through verified pages, or any host when the goal names none and the
        caller grants none.
        """
        granted = self._granted_scope
        if granted is None:
            return "caller-granted scope is unavailable"
        effect = str(action.get("effect_class") or "read_only").strip().casefold()
        is_write = effect in _WRITE_EFFECTS or action.get("task_kind") == "mutate"
        if is_write:
            hosts: frozenset[str] | None = granted.hosts
        elif self._reads_unrestricted:
            hosts = None
        else:
            hosts = frozenset(granted.hosts or ()) | frozenset(self._linked_hosts)
        scope = GrantedScope(hosts=hosts, auth_states=granted.auth_states, commit_approved=granted.commit_approved)
        try:
            error = check_scope(action, scope)
            if error and is_write and not granted.hosts and "host" in error:
                error += " (the goal names no host; writes need an explicit host grant)"
            return error
        except Exception as e:  # noqa: BLE001 - policy failures fail closed rather than executing
            return f"scope check failed closed: {type(e).__name__}: {str(e)[:200]}"

    def _prepare_leaf_spec(self, action: CompassAction) -> tuple[StepSpec | None, str | None]:
        if action.type == "run_step":
            return self._prepare_run_spec(action)
        if action.type == "call_action":
            return self._prepare_call_action_spec(action)
        if action.type == "create_action":
            return self._prepare_create_action_spec(action)
        return None, f"unsupported leaf action {action.type!r}"

    def _prepare_call_action_spec(self, action: CompassAction) -> tuple[StepSpec | None, str | None]:
        """Resolve a planner action id to its verified shape, then build a normal leaf StepSpec.

        Resolution errors are planner-facing and happen before admission, so they consume no leaf.
        """
        try:
            raw_action_id = self._resolve_refs(action.action_id)
            if not isinstance(raw_action_id, str) or not raw_action_id.strip():
                raise ResolutionError("call_action requires a non-empty action_id")
            wanted_id = raw_action_id.strip()
            self._resolved_call_action_ids[action.id] = wanted_id
            split = actions_api.split_action_id(wanted_id)
            if split is None:
                raise ResolutionError("call_action action_id must have the form <site-key>:<shape-key>")
            site_key, shape_key = split
            host, key_state = auth.split(site_key)
            key_state = canonical_auth_state(key_state)
            requested_state = canonical_auth_state(action.auth_state)
            if requested_state != key_state:
                raise ResolutionError("call_action auth_state does not match the auth-qualified action_id")
            access_error = self._private_catalog_access_error(host, key_state)
            if access_error:
                raise ResolutionError(access_error)
            raw_params = self._resolve_refs(action.params)
            signature, valid = actions_api.find_action(site_key, wanted_id)
            created_override = self._created_action_signatures.get(wanted_id)
            if isinstance(created_override, dict):
                signature = copy.deepcopy(created_override)
            valid_payload = actions_api.compact_valid_actions(valid)
            if signature is None or not signature.get("callable"):
                raise ResolutionError(
                    "unknown action_id " + wanted_id + " for " + site_key + "; valid callable actions: "
                    + json.dumps(valid_payload, ensure_ascii=False, sort_keys=True)
                )
            raw_aliases = action.raw.get("param_aliases") if isinstance(action.raw, dict) else None
            if isinstance(raw_aliases, dict) and raw_aliases:
                raw_fixed = action.raw.get("fixed_params") if isinstance(action.raw.get("fixed_params"), dict) else {}
                signature = actions_api.apply_param_aliases(signature, raw_aliases, raw_fixed)
            if not isinstance(raw_params, dict):
                raise ResolutionError("call_action params must resolve to an object; expected params: "
                                      + ", ".join(signature.get("param_names") or []))
            params, error = actions_api.validate_params(signature, raw_params)
            if error:
                self._call_action_resolved_params[action.id] = dict(raw_params)
                raise ResolutionError(error + "; valid callable actions: "
                                      + json.dumps(valid_payload, ensure_ascii=False, sort_keys=True))
            self._call_action_resolved_params[action.id] = dict(params or {})
            if (wanted_id, self._canonical_call_action_binding(action)) in self._unparameterisable_actions:
                raise ResolutionError(
                    f"call_action {wanted_id} is not parameterisable for this exact parameter binding; "
                    "use run_step instead, or use a materially different binding"
                )
            donor = signature.get("shape_example_params") or signature.get("example_params") or {}
            slot_locations = signature.get("slot_locations") if isinstance(signature.get("slot_locations"), dict) else None
            task, error = actions_api.render_task_text(signature.get("example_task") or "", donor, params or {}, slot_locations)
            if error:
                raise ResolutionError(error)
            start_url, error = actions_api.render_start_url_checked(signature.get("start_url_template"), donor, params or {}, slot_locations)
            if error:
                raise ResolutionError(error)
            consistency_error = actions_api.validate_rendered_substitutions(
                donor, params or {}, slot_locations, task, start_url)
            if consistency_error:
                raise ResolutionError(consistency_error)
            contract = signature.get("output_contract") if isinstance(signature.get("output_contract"), dict) else {}
            run_like = CompassAction(
                id=action.id, type="run_step", task=task, site=host, start_url=start_url,
                task_kind=str(contract.get("task_kind") or signature.get("task_kind") or "extract_value"),
                effect_class=str(contract.get("effect_class") or signature.get("effect_class") or "read_only"),
                output_schema=copy.deepcopy(contract.get("output_schema")) if isinstance(contract.get("output_schema"), dict) else None,
                postcondition=copy.deepcopy(contract.get("postcondition")) if isinstance(contract.get("postcondition"), dict) else None,
                session=action.session, auth_state=key_state,
                raw={"answer_format": contract.get("answer_format")} if isinstance(contract.get("answer_format"), str) else {},
            )
            spec, spec_error = self._prepare_run_spec(run_like)
            if spec_error:
                return None, spec_error
            shape_rows = []
            try:
                shape_rows = store.shapes_for(site_key)
            except Exception:  # noqa: BLE001 - the exact binding path can still run
                shape_rows = []
            row = next((s for s in shape_rows if s.get("key") == shape_key), {})
            fixed = row.get("fixed") if isinstance(row.get("fixed"), dict) else {}
            signature_fixed = signature.get("fixed_params") if isinstance(signature.get("fixed_params"), dict) else {}
            forced_params = {**fixed, **signature_fixed, **(params or {})}
            self._forced_action_shapes[action.id] = (shape_key, forced_params)
            self._call_action_changed_params[action.id] = {
                str(name): str(value) for name, value in (params or {}).items()
                if str(value) != str((donor or {}).get(name, ""))
            }
            # contract.StepSpec has no declared field for this yet; the leaf-side binding change reads
            # the attribute duck-typed here, just as it does for max_external_operations.
            spec.forced_params = copy.deepcopy(forced_params)
            return spec, None
        except (ResolutionError, ValueError, TypeError) as e:
            self._forced_action_shapes.pop(action.id, None)
            self._call_action_changed_params.pop(action.id, None)
            return None, str(e)

    def _prepare_create_action_spec(self, action: CompassAction) -> tuple[StepSpec | None, str | None]:
        """Validate declared parameters verbatim against the resolved task/start URL.

        The leaf then follows normal admission, grounding, writing, verification and contract checks.
        """
        try:
            raw_params = self._resolve_refs(action.params)
            if not isinstance(raw_params, dict) or not raw_params:
                raise ResolutionError("create_action requires at least one declared param")
            params: dict[str, str] = {}
            for name, value in raw_params.items():
                if not actions_api.validate_param_name(name):
                    raise ResolutionError(f"invalid create_action param name {name!r}")
                if value is None or isinstance(value, (bool, dict, list, tuple, set)):
                    raise ResolutionError(f"create_action param {name!r} must be a scalar string/number")
                text = str(value).strip()
                if not text:
                    raise ResolutionError(f"create_action param {name!r} must be non-empty")
                params[str(name)] = text
            run_like = dataclass_replace(action, type="run_step", action_id=None, params={})
            spec, error = self._prepare_run_spec(run_like)
            if error:
                return None, error
            haystack = (spec.task or "") + chr(10) + (spec.start_url or "")
            absent = [name for name, value in params.items() if value not in haystack]
            if absent:
                raise ResolutionError(
                    "declared param value(s) do not appear verbatim in task/start_url: " + ", ".join(sorted(absent))
                )
            self._create_action_params[action.id] = params
            self._create_action_ids.add(action.id)
            return spec, None
        except (ResolutionError, ValueError, TypeError) as e:
            self._create_action_params.pop(action.id, None)
            return None, str(e)

    def _prepare_run_spec(self, action: CompassAction) -> tuple[StepSpec | None, str | None]:
        try:
            task = self._resolve_refs(action.task)
            if isinstance(task, (dict, list)):
                task = json.dumps(task, ensure_ascii=False)
            if not isinstance(task, str) or not task.strip():
                raise ResolutionError("run_step requires a non-empty task")

            start_url = self._resolve_refs(action.start_url) if action.start_url else None
            if start_url is not None and not isinstance(start_url, str):
                start_url = str(start_url)
            site = self._resolve_refs(action.site or action.host) if (action.site or action.host) else None
            if site is not None and not isinstance(site, str):
                site = str(site)
            if not site and start_url:
                site = start_url
            if not site:
                raise ResolutionError("run_step requires site/host or a start_url")
            # The Atlas site key is built only from this bare authority plus a separately granted
            # auth_state; a planner string such as "host#state" can never select a signed-in map.
            site = canonical_site(site)
            auth_state = canonical_auth_state(action.auth_state)

            url_error = validate_start_url(start_url, site) if start_url else None
            if url_error:
                raise ResolutionError(url_error)
            if not start_url:
                report = self.registry.inspect_site(auth.keyed(site, auth_state))
                start_url = report.base_url or default_start_url(site)
                url_error = validate_start_url(start_url, site)
                if url_error:
                    raise ResolutionError(url_error)

            output_schema = self._resolve_refs(action.output_schema) if action.output_schema else None
            if output_schema is not None:
                if not isinstance(output_schema, dict):
                    raise ResolutionError("output_schema must be an object")
                output_schema = dict(output_schema)
                aliases = {"int": "integer", "float": "number", "bool": "boolean", "str": "string", "list": "array", "dict": "object"}
                field_types = output_schema.get("field_types")
                if field_types is not None:
                    if not isinstance(field_types, dict):
                        raise ResolutionError("output_schema field_types must be an object")
                    normalized = {}
                    for field, type_name in field_types.items():
                        if not isinstance(type_name, str):
                            raise ResolutionError(f"output_schema field_types.{field} must be a string")
                        normalized[field] = aliases.get(type_name.strip().casefold(), type_name.strip().casefold())
                    output_schema["field_types"] = normalized
                if "type" in output_schema and isinstance(output_schema["type"], str):
                    output_schema["type"] = aliases.get(output_schema["type"].strip().casefold(), output_schema["type"].strip().casefold())
            postcondition = self._resolve_refs(action.postcondition) if action.postcondition else None
            effect = self._classified_effect(task, action.effect_class, action.task_kind)
            session_label = action.session
            if not session_label and (action.task_kind == "mutate" or effect != "read_only"):
                # A mutation must be observable in the same live page if it fails.  Give it an implicit per-host
                # session when the planner forgot to name one; the handle is closed at the end of the triage run.
                session_label = f"mutation:{normalize_host(site) or site}"
            session_id = self._session_id(session_label) if session_label else None
            answer_format = action.raw.get("answer_format") if isinstance(action.raw.get("answer_format"), str) else None
            spec = StepSpec(
                task=task.strip(),
                site=site,
                start_url=start_url,
                id=action.id,
                task_kind=action.task_kind,
                effect_class=effect,
                output_schema=output_schema,
                postcondition=postcondition,
                session_id=session_id,
                auth_state=auth_state,
                answer_format=answer_format,
                approved_commit=self._commit_approved,
                # The compass owns mutation replay policy. A planner can never opt a write back
                # into the leaf's internal retry path.
                allow_mutation_retry=False,
            )
            # Engine-side approval accounting can stop later leaves, but cannot interrupt work already
            # inside one leaf. The contractual leaf handoff is the declared StepSpec field
            # ``spec.max_external_operations``; leaf-side enforcement is owned by the leaf runtime.
            # Write allowances are assigned only at admission, when that leaf's own operations are
            # reserved. Assigning the remaining balance here would let every leaf prepared in one
            # batch spend the whole balance independently.
            spec.max_external_operations = 0 if spec.effect_class != "external_commit" else None
            operator_hosts = self._active_operator_hosts()
            if operator_hosts is not None:
                spec.operator_allowed_hosts = tuple(operator_hosts)
            return spec, None
        except (ResolutionError, ValueError, TypeError) as e:
            return None, str(e)

    @staticmethod
    def _create_action_shape_params(store_key: str, spec: StepSpec) -> dict[str, str]:
        """Canonical exact binding params for this task when its shape already exists."""
        try:
            contract_key = output_contract_key(spec)
            indexed = store.indexed_task(store_key, spec.task, contract_key)
            shape_key = str((indexed or {}).get("shape_key") or (indexed or {}).get("key") or "")
            shape = next((row for row in store.shapes_for(store_key) if str(row.get("key")) == shape_key), None) if shape_key else None
            if not isinstance(shape, dict):
                return {}
            slots = shape.get("slots") if isinstance(shape.get("slots"), dict) else {}
            fixed = shape.get("fixed") if isinstance(shape.get("fixed"), dict) else {}
            return {str(k): str(v) for k, v in {**slots, **fixed}.items()}
        except Exception:  # noqa: BLE001 - no readable prior shape means no proven prior binding
            return {}

    @staticmethod
    def _create_action_binding_snapshot(store_key: str, spec: StepSpec, params: dict[str, str]) -> set[str]:
        """Exact indexed-binding identities for this create, independent of the bounded action catalog.

        Identity is shape + exact task + output-contract key + exact params.  Verification timestamps,
        answer-signature details and catalog ranking are deliberately not part of it, so an upsert of a
        pre-existing binding is not mistaken for creation merely because that shape was outside the
        planner-facing top-N catalog.
        """
        contract_key = output_contract_key(spec)
        wanted_params = {str(k): str(v) for k, v in (params or {}).items()}
        try:
            rows = actions_api.shape_bindings(store_key)
        except Exception:  # noqa: BLE001 - absence of a readable registry is treated as no prior binding
            rows = []
        out = set()
        for row in rows:
            row_params = row.get("params") if isinstance(row.get("params"), dict) else {}
            normalized = {str(k): str(v) for k, v in row_params.items()}
            if (str(row.get("task_key") or "") == spec.task
                    and str(row.get("contract_key") or "") == contract_key
                    and normalized == wanted_params):
                out.add(_canonical_json([row.get("shape_key"), row.get("task_key"), contract_key, normalized]))
        return out

    def _execute_prepared_run(self, action: CompassAction, spec: StepSpec, tracker: BudgetTracker) -> None:
        if not self._admit_run(action, spec, tracker):
            return
        if action.type == "create_action":
            store_key = auth.keyed(spec.site or "", spec.auth_state)
            try:
                self._create_action_prior_ids[action.id] = {
                    str(sig.get("action_id") or "") for sig in actions_api.action_signatures(store_key)
                }
            except Exception:  # noqa: BLE001 - absence of a readable registry is treated as no prior actions
                self._create_action_prior_ids[action.id] = set()
            self._create_action_prior_bindings[action.id] = self._create_action_binding_snapshot(
                store_key, spec, self._create_action_shape_params(store_key, spec)
            )
            try:
                mapped, map_info, _map_duration, _map_cached = self._ensure_map_with_tracking(store_key, spec.start_url, stale=False)
            except Exception as e:  # noqa: BLE001 - mapping is an external boundary
                self._record_diagnosed_failure(action, "failed", host=spec.site,
                                               error=f"ensure_map before create_action failed: {type(e).__name__}: {str(e)[:220]}",
                                               effect_class=spec.effect_class, task_kind=spec.task_kind)
                return
            if not mapped:
                detail = (map_info or {}).get("external") or (map_info or {}).get("error") or "site could not be mapped"
                status = "external" if (map_info or {}).get("external") else "failed"
                self._record_diagnosed_failure(action, status, host=spec.site,
                                               error=f"ensure_map before create_action failed: {detail}",
                                               effect_class=spec.effect_class, task_kind=spec.task_kind)
                return
        t0 = time.perf_counter()
        try:
            value = self._call_with_deadline(lambda: self._call_leaf(spec), f"leaf step {spec.id}", spec)
            self._postprocess_leaf(action, spec, value, None, time.perf_counter() - t0, tracker=tracker)
        except DeadlineExceeded:
            raise
        except Exception as e:  # noqa: BLE001 - leaf exceptions are receipt failures
            self._postprocess_leaf(action, spec, None, f"{type(e).__name__}: {str(e)[:240]}",
                                   time.perf_counter() - t0, tracker=tracker, call_exception=e)

    def _admit_run(self, action: CompassAction, spec: StepSpec, tracker: BudgetTracker) -> bool:
        """The one admission gate every leaf passes before it is submitted, sequential or parallel.

        Checks effect classification, caller scope (hosts, auth state, commit approval), verified-read
        reuse and failed-request dedupe, write locks and mutation repeats, then consumes a step. Returns
        True when the leaf may run; otherwise records why and returns False.
        """
        if not self._accepting:
            raise DeadlineExceeded(f"{self._timeout_reason()}; not accepting new work")
        effect = self._classified_effect(spec.task, spec.effect_class, spec.task_kind)
        if effect != spec.effect_class:
            self._record_simple_trace(action, "blocked_policy", host=spec.site,
                                      error=f"effect class {spec.effect_class!r} understates classified {effect!r}")
            return False
        try:
            if canonical_site(spec.site) != spec.site or canonical_auth_state(spec.auth_state) != spec.auth_state:
                raise ValueError("leaf site/auth_state is not canonical")
        except ValueError as e:
            self._record_simple_trace(action, "blocked_policy", host=spec.site, error=str(e))
            return False
        scope_payload = action.to_dict()
        scope_payload.update({
            "host": spec.site,
            "site": spec.site,
            "start_url": spec.start_url,
            "task": spec.task,
            "task_kind": spec.task_kind,
            "effect_class": spec.effect_class,
            "auth_state": spec.auth_state,
        })
        if self._is_write_spec(spec) and self._approval_violation is not None:
            error = str(self._approval_violation.get("error") or "approval violation; further writes are stopped")
            self._record_simple_trace(action, "blocked_policy", error=error, host=spec.site)
            return False
        unsafe_key = self._unsafe_operation_key(spec)
        if unsafe_key in self._unsafe_replay_operation_keys:
            self._record_simple_trace(action, "blocked_policy", host=spec.site,
                                      error="operation observed causing a write during plan replay; it is never re-dispatched")
            return False
        operator_error = self._operator_payload_error(scope_payload)
        if operator_error:
            self._record_simple_trace(action, "blocked_policy", error=operator_error, host=spec.site)
            return False
        scope_error = self._check_action_scope(scope_payload)
        if scope_error:
            if spec.effect_class == "external_commit" and not self._commit_approved:
                self._approval_override = {"reason": f"external commit blocked: {scope_error}",
                                           "action_id": action.id, "gate": "step"}
            self._record_simple_trace(action, "blocked_policy", error=scope_error, host=spec.site)
            return False

        read_key = self._read_dedupe_key(spec) if action.type != "create_action" else None
        if read_key:
            cached = self._read_receipt_cache.get(read_key)
            if cached is not None:
                action.raw = dict(action.raw)
                action.raw["reused_verified_output_from"] = cached.get("action_id")
                self._record_value_trace(
                    action, status="ok", output=cached.get("output"), host=cached.get("host") or spec.site,
                    latency=0.0, receipt=cached.get("receipt"), grounded=True, reused=True,
                )
                return False
            if read_key in self._read_failure_fingerprints:
                self._record_simple_trace(
                    action, "skipped", host=spec.site,
                    error="same read-only request already failed or abstained in this run; materially change it instead of repeating it",
                )
                return False

        reason = commit_block_reason(spec, self._commit_approved)
        if reason:
            error = f"external commit blocked: {reason}"
            self._approval_override = {"reason": error, "action_id": action.id, "gate": "step"}
            self._record_simple_trace(action, "blocked_policy", error=error, host=spec.site)
            return False
        write_lock_error = self._write_lock_reason(spec)
        if write_lock_error:
            self._record_simple_trace(action, "skipped", error=write_lock_error, host=spec.site)
            return False
        fingerprint = self._mutation_fingerprint(spec)
        if fingerprint in self._mutation_successes:
            cached = self._mutation_successes[fingerprint]
            action.raw = dict(action.raw)
            action.raw["reused_successful_mutation_from"] = cached.get("action_id")
            self._record_value_trace(
                action, status="ok", output=cached.get("output"), host=cached.get("host") or spec.site,
                latency=0.0, receipt=cached.get("receipt"), grounded=bool(cached.get("grounded")), reused=True,
            )
            return False
        if fingerprint in self._mutation_failure_fingerprints:
            self._record_simple_trace(
                action, "skipped", host=spec.site,
                error="same mutating step already failed in this run; exact single-shot mutation repeats are refused",
            )
            return False
        implied_commits = implied_external_commit_count(spec.task) if spec.effect_class == "external_commit" else 0
        if spec.effect_class == "external_commit" and self._commit_approvals_remaining < implied_commits:
            error = (f"external commit approval insufficient: task implies {implied_commits} operation(s), "
                     f"but only {self._commit_approvals_remaining} approved operation(s) remain; fresh approval is required")
            self._approval_override = {"reason": error, "action_id": action.id, "gate": "step",
                                       "required_commit_count": implied_commits,
                                       "approved_commit_count": int(self._approved_commit_count)}
            self._record_simple_trace(action, "blocked_policy", error=error, host=spec.site)
            return False
        if not self._consume_step(tracker):
            self._record_simple_trace(action, "skipped", error="step budget exhausted before execution", host=spec.site)
            return False
        if spec.effect_class == "external_commit":
            self._commit_approvals_remaining -= implied_commits
            self._commit_operations_reserved += implied_commits
            self._commit_reservations[action.id] = implied_commits
            # The leaf may consume only the operations reserved for this leaf at this admission.
            # In particular, it must not inherit the larger balance that existed when a batch of
            # sibling write leaves was prepared.
            spec.max_external_operations = implied_commits
        else:
            spec.max_external_operations = 0
        return True

    def _call_leaf(self, spec: StepSpec) -> Any:
        """Invoke the leaf exactly once, with signature inspection separated from execution."""
        try:
            sig = inspect.signature(self.solve_step)
            params = sig.parameters
            accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
            extended = accepts_kwargs or "max_writes" in params
        except (TypeError, ValueError):
            params, extended = {}, False
        # A leaf that takes an explicit time bound gets a live deadline reader, not a stale float:
        # progress credit earned by a sibling after this leaf starts must extend what the leaf observes.
        timing: dict[str, Any] = {}
        if self._budget_tracker is not None:
            tracker = self._budget_tracker
            if "deadline" in params:
                timing["deadline"] = lambda: tracker.deadline
            if "max_time_s" in params:
                timing["max_time_s"] = tracker.remaining_s()
        if extended:
            forced = self._forced_action_shapes.get(spec.id)
            kwargs = dict(timing)
            if forced and (accepts_kwargs or "shape_id" in params):
                kwargs["shape_id"] = forced[0]
            operator_hosts = self._active_operator_hosts()
            if operator_hosts is not None and (accepts_kwargs or "allowed_hosts" in params):
                kwargs["allowed_hosts"] = tuple(operator_hosts)
            reuse = spec.id not in self._create_action_ids
            return self.solve_step(spec, self.leaf_model_name, max_writes=self.max_writes, verify_model=None,
                                   reuse=reuse, legacy=False, **kwargs)
        return self.solve_step(spec, self.leaf_model_name, **timing)

    def _planner_pending_after(self, action: CompassAction) -> bool:
        """Whether planned non-terminal work remains after ``action``, or another planner turn is required."""
        remaining = set(self._planner_batch_work_ids)
        remaining.discard(action.id)
        return bool(remaining) or not self._planner_batch_has_terminal

    @staticmethod
    def _leaf_identity_evidence(param: str, value: str, receipt: ExecutionReceipt) -> bool | None:
        """Verified leaf target-binding evidence for one changed param, or None when absent.

        The leaf-owned contract is ``receipt.evidence["identity_bound"]``: a bool applying to every
        target parameter, or a mapping keyed by parameter name/value.  ``target_evidence`` and
        ``target_identity`` are accepted as detail-carrying spellings of the same leaf assertion.
        An explicit false/empty entry is negative evidence, not an invitation to fall back.
        """
        evidence = receipt.evidence if isinstance(receipt.evidence, dict) else {}
        present = [key for key in ("identity_bound", "target_evidence", "target_identity") if key in evidence]
        if not present:
            return None

        def scalar_matches(entry: Any) -> bool:
            if isinstance(entry, bool):
                return entry
            if entry is None:
                return False
            if isinstance(entry, (str, int, float)):
                return str(entry).casefold() == str(value).casefold()
            return bool(entry)

        for key in present:
            entry = evidence.get(key)
            if isinstance(entry, dict):
                if param in entry:
                    return scalar_matches(entry[param])
                if str(value) in entry:
                    return scalar_matches(entry[str(value)])
                named = entry.get("param", entry.get("name", entry.get("param_name")))
                if named is not None and str(named) != param:
                    return False
                target = entry.get("value", entry.get("target", entry.get("param_value")))
                if target is not None and not scalar_matches(target):
                    return False
                for marker in ("bound", "ok", "passed", "verified"):
                    if marker in entry:
                        return bool(entry[marker])
                if target is not None:
                    return True
                return bool(entry)
            if isinstance(entry, list):
                matching = []
                for item in entry:
                    if not isinstance(item, dict):
                        matching.append(item)
                        continue
                    named = item.get("param", item.get("name", item.get("param_name")))
                    if named is not None and str(named) != param:
                        continue
                    target = item.get("value", item.get("target", item.get("param_value")))
                    if target is not None and str(target).casefold() != str(value).casefold():
                        continue
                    matching.append(item)
                if matching:
                    return all(scalar_matches(item.get("bound", item.get("ok", item)))
                               if isinstance(item, dict) else scalar_matches(item)
                               for item in matching)
                return False
            if isinstance(entry, bool) and entry is True and param:
                target = evidence.get("identity_target", evidence.get("target_token"))
                if target is not None:
                    return str(target).casefold() == str(value).casefold()
                return False
            return scalar_matches(entry)
        return None

    @classmethod
    def _param_value_reflected(cls, value: str, receipt: ExecutionReceipt, param: str = "") -> bool:
        evidence = receipt.evidence if isinstance(receipt.evidence, dict) else {}
        if "identity_bindings" in evidence:
            bindings = evidence.get("identity_bindings")
            if not isinstance(bindings, (list, tuple)):
                return False
            matching = []
            for row in bindings:
                if not isinstance(row, dict):
                    continue
                slot = row.get("slot", row.get("param", row.get("name", row.get("param_name"))))
                if str(slot or "") == str(param):
                    matching.append(row)
            for row in matching:
                target = row.get("target_token", row.get("value", row.get("target")))
                if target is not None and str(target).casefold() == str(value).casefold() and row.get("path"):
                    return True
            return False
        evidence_verdict = cls._leaf_identity_evidence(param, value, receipt)
        if evidence_verdict is not None:
            return evidence_verdict
        forms = {str(spelling) for _form, spelling in actions_api._url_form_pairs(value)}
        forms.add(str(value))
        url = (receipt.final_url or "").casefold()
        title = str(receipt.final_title or "")
        try:
            output_text = json.dumps(receipt.output, ensure_ascii=False, sort_keys=True, default=str).casefold()
        except (TypeError, ValueError):
            output_text = str(receipt.output).casefold()
        for spelling in forms:
            if not spelling:
                continue
            if spelling.casefold() in url or spelling.casefold() in output_text:
                return True
            if title and scriptgen._target_text_reflected(spelling, title):
                return True
        return False

    def _invalidate_unreflected_call_action_params(self, action: CompassAction, receipt: ExecutionReceipt) -> None:
        if action.type != "call_action" or not receipt.ok:
            return
        changed = self._call_action_changed_params.get(action.id) or {}
        missing = [name for name, value in changed.items() if not self._param_value_reflected(value, receipt, name)]
        if not missing:
            return
        receipt.status = "failed"
        receipt.verified = False
        receipt.output = None
        receipt.output_type = "none"
        receipt.errors.insert(0, "call_action param not reflected: " + ", ".join(sorted(missing)))

    def _account_leaf_receipt(self, receipt: ExecutionReceipt, public: dict[str, Any]) -> None:
        self.receipts.append(public)
        self.leaf_llm_calls += float(receipt.llm_calls or 0.0)
        self.leaf_usd += float(receipt.usd or 0.0)
        self.leaf_usd_held += receipt_usd_held(receipt)

    @staticmethod
    def _raw_receipt_snapshot(value: Any) -> dict[str, Any] | None:
        """Copy the pre-normalization receipt surface without letting later mutation rewrite it."""
        if isinstance(value, ExecutionReceipt):
            raw = value.to_dict()
        elif isinstance(value, dict):
            raw = value
        else:
            return None
        try:
            return copy.deepcopy(raw)
        except Exception:  # noqa: BLE001 - a shallow dict copy is still pre-normalization evidence
            return dict(raw)

    @staticmethod
    def _audit_checker():
        return getattr(diagnostics, "is_receipt_audit_clean_readonly", None)

    @staticmethod
    def _raw_receipt_has_readonly_write(raw_receipt: dict[str, Any] | None, spec: StepSpec) -> bool:
        """Apply Compass's existing passive-request semantics to a raw unsafe-method verdict."""
        if not isinstance(raw_receipt, dict):
            return True
        evidence = raw_receipt.get("evidence") if isinstance(raw_receipt.get("evidence"), dict) else {}
        page = spec.start_url or raw_receipt.get("final_url") or spec.site
        for source in (raw_receipt, evidence):
            requests = source.get("requests")
            if not isinstance(requests, (list, tuple)):
                continue
            for req in requests:
                if isinstance(req, dict):
                    method = str(req.get("method") or "").upper()
                elif isinstance(req, (list, tuple)) and req:
                    method = str(req[0] or "").upper()
                else:
                    return True
                if method and method not in {"GET", "HEAD", "OPTIONS"} and request_is_write_for_read_only(req, page):
                    return True
        return False

    @staticmethod
    def _raw_receipt_has_mutation_signal(raw_receipt: dict[str, Any] | None) -> bool:
        if not isinstance(raw_receipt, dict):
            return False
        evidence = raw_receipt.get("evidence") if isinstance(raw_receipt.get("evidence"), dict) else {}
        sources = (raw_receipt, evidence) if evidence else (raw_receipt,)
        mutation_keys = {
            "mutations", "mutation", "side_effect", "side_effects",
            "action_mutated", "mutated", "write_observed", "cookie_change", "storage_change",
        }
        return any(bool(source.get(key)) for source in sources for key in mutation_keys)

    def _raw_mutation_signal_only_passive(self, raw_receipt: dict[str, Any] | None, spec: StepSpec) -> bool:
        """Whether a mutation_signal verdict came only from passive browser/storage observations."""
        if not isinstance(raw_receipt, dict):
            return False
        evidence = raw_receipt.get("evidence") if isinstance(raw_receipt.get("evidence"), dict) else {}
        mutation_keys = {
            "action_mutated", "mutated", "cookie_change", "cookies_changed", "storage_change",
            "local_storage_change", "session_storage_change",
        }
        saw_passive_side_effect = False
        for source in (raw_receipt, evidence):
            if source.get("mutations") or any(source.get(k) for k in mutation_keys):
                return False
            for effect in source.get("side_effects") or []:
                if not isinstance(effect, dict):
                    return False
                saw_passive_side_effect = True
                if effect.get("kind") == "http_write" and request_is_write_for_read_only(effect, spec.start_url or spec.site):
                    return False
        return saw_passive_side_effect and not self._raw_receipt_has_readonly_write(raw_receipt, spec)

    @staticmethod
    def _raw_receipt_request_audit_complete(raw_receipt: dict[str, Any] | None) -> bool:
        """Legacy-checker completeness preflight: an explicit, structurally valid request log.

        Newer diagnostics versions own this validation inside ``is_receipt_audit_clean_readonly``.
        This helper exists only so the pre-flag checker cannot report ``mutation_signal`` before it
        has even looked at a missing or malformed request log and thereby mask the incomplete audit.
        """
        if not isinstance(raw_receipt, dict):
            return False
        evidence = raw_receipt.get("evidence") if isinstance(raw_receipt.get("evidence"), dict) else {}
        sources = (raw_receipt, evidence) if evidence else (raw_receipt,)
        incomplete_keys = {
            "requests_truncated", "requests_lost", "request_audit_error", "requests_error",
            "audit_incomplete", "request_audit_incomplete", "network_audit_incomplete", "network_audit_lost",
        }
        pre_dispatch = False
        saw_explicit_audit = False
        for source in sources:
            if (source.get("dispatched") is False or source.get("pre_dispatch") is True
                    or source.get("not_dispatched") is True):
                pre_dispatch = True
            if any(source.get(key) for key in incomplete_keys):
                return False
            if source.get("audit_complete") is False or source.get("request_audit_complete") is False:
                return False
        for source in sources:
            if "requests" not in source:
                continue
            requests = source.get("requests")
            if requests is None or not isinstance(requests, (list, tuple)):
                return False
            saw_explicit_audit = True
            for entry in requests:
                if isinstance(entry, dict):
                    method, url = entry.get("method"), entry.get("url")
                elif isinstance(entry, (list, tuple)) and len(entry) >= 2:
                    method, url = entry[0], entry[1]
                else:
                    return False
                if not isinstance(method, str) or not method.strip():
                    return False
                if not isinstance(url, str) or not url.strip():
                    return False
        return saw_explicit_audit or pre_dispatch

    def _audit_leaf_raw_receipt(self, raw_receipt: dict[str, Any] | None,
                                action: CompassAction, spec: StepSpec) -> tuple[bool, str]:
        """One fail-closed read-only audit verdict for a physical leaf attempt."""
        checker = self._audit_checker()
        if checker is None:
            return False, "audit_checker_unavailable"
        kwargs = {
            "expected_effect": spec.effect_class,
            "task_kind": spec.task_kind,
            "action_type": action.type,
            "require_leaf_action_type": action.type in {"run_step", "call_action"},
        }
        passive_delegated = _callable_accepts_kwarg(checker, "allow_passive_browser_side_effects")
        if passive_delegated:
            kwargs["allow_passive_browser_side_effects"] = True
        if _callable_accepts_kwarg(checker, "allow_script_actions"):
            # Normal read-only browsing scripts call Page.goto / Locator.click while remaining
            # 100% GET-only with zero mutations; auto-retry stays stricter via diagnose_action_failure.
            kwargs["allow_script_actions"] = True
        try:
            verdict = checker(raw_receipt, **kwargs)
        except Exception as e:  # noqa: BLE001 - audit errors fail closed
            return False, f"audit_checker_error:{type(e).__name__}"
        if not isinstance(verdict, (tuple, list)) or len(verdict) != 2:
            return False, "audit_checker_malformed_verdict"
        clean, reason = bool(verdict[0]), str(verdict[1] or ("clean_readonly" if verdict[0] else "audit_unclean"))
        mutation_signalled = self._raw_receipt_has_mutation_signal(raw_receipt)
        mutation_safe_for_passive_network = (
            not mutation_signalled or self._raw_mutation_signal_only_passive(raw_receipt, spec)
        )
        if (not clean and reason == "unsafe_method"
                and self._raw_receipt_request_audit_complete(raw_receipt)
                and mutation_safe_for_passive_network
                and not self._raw_receipt_has_readonly_write(raw_receipt, spec)):
            # The shared checker is deliberately method-conservative. Compass's passive network
            # classifier may downgrade only a complete request audit; a missing or malformed log
            # can never be laundered into a clean passive beacon/form navigation.
            return True, "clean_readonly_passive_requests"
        if passive_delegated:
            return clean, reason
        if not self._raw_receipt_request_audit_complete(raw_receipt):
            return clean, reason
        if not clean and reason == "mutation_signal" and self._raw_mutation_signal_only_passive(raw_receipt, spec):
            # Compatibility only for a pre-flag diagnostics checker. Current diagnostics owns
            # passive browser-side-effect classification through allow_passive_browser_side_effects.
            return True, "clean_readonly_passive_browser_state"
        return clean, reason

    def _record_leaf_attempt_audit(self, action: CompassAction, spec: StepSpec,
                                   receipt: ExecutionReceipt, raw_receipt: dict[str, Any] | None,
                                   clean: bool, reason: str) -> dict[str, Any]:
        """Remember the physical-attempt audit outside all evidence/replay rollback."""
        self._leaf_attempt_audit_seq += 1
        record = {
            "attempt": self._leaf_attempt_audit_seq,
            "action_id": action.id,
            "action_type": action.type,
            "task_kind": spec.task_kind,
            "effect_class": spec.effect_class,
            "receipt_status": receipt.status,
            "clean": bool(clean),
            "reason": str(reason),
        }
        self._leaf_attempt_audits.append(record)
        return record

    def _should_retry_readonly(self, action: CompassAction, spec: StepSpec, public: dict[str, Any], diag: Any,
                               *, audit_clean: bool) -> bool:
        if action.type not in {"run_step", "call_action"}:
            return False
        if not audit_clean:
            return False
        if not getattr(diag, "auto_retry_readonly", False):
            return False
        if spec.effect_class != "read_only" or spec.task_kind == "mutate":
            return False
        if self._receipt_write_or_audit_unsafe(public):
            return False
        if action.id in self._readonly_retried_action_ids or self._readonly_retries_used >= 2:
            return False
        try:
            remaining = self._require_time("read-only leaf retry")
        except DeadlineExceeded:
            return False
        return remaining >= 30.0

    def _postprocess_leaf(self, action: CompassAction, spec: StepSpec, value: Any,
                          call_error: str | None, latency: float, tracker: BudgetTracker | None = None,
                          call_exception: BaseException | None = None) -> None:
        if call_error is not None:
            attempts = 0
            usd_settled = 0.0
            usd_reserved = 0.0
            if call_exception is not None:
                try:
                    attempts = max(0, int(getattr(call_exception, "attempts", 0) or 0))
                except (TypeError, ValueError):
                    attempts = 0
                try:
                    usd_settled = max(0.0, float(getattr(call_exception, "usd_settled", 0.0) or 0.0))
                    usd_reserved = max(0.0, float(getattr(call_exception, "usd_reserved", 0.0) or 0.0))
                except (TypeError, ValueError):
                    usd_settled = usd_reserved = 0.0
            not_dispatched = bool(call_exception is not None and getattr(call_exception, "atlas_not_dispatched", False))
            evidence = ({"not_dispatched": True, "pre_dispatch": True, "requests": [], "infra_error": True,
                         "infra_kind": str(getattr(call_exception, "atlas_infra_kind", "model_call_before_dispatch"))}
                        if not_dispatched else {"requests_lost": True})  # otherwise the leaf ran; its log is gone
            if usd_reserved:
                evidence["usd_held"] = usd_reserved
            raw_receipt = {
                "task_id": spec.id, "site": spec.site or "", "task_kind": spec.task_kind,
                "effect_class": spec.effect_class, "status": "failed", "verified": False,
                "output": None, "output_type": "none", "final_url": spec.start_url,
                "session_id": spec.session_id, "errors": [call_error], "llm_calls": float(attempts),
                "usd": usd_settled, "evidence": copy.deepcopy(evidence),
            }
            receipt = ExecutionReceipt(task_id=spec.id, site=spec.site or "", task_kind=spec.task_kind,
                                       effect_class=spec.effect_class, status="failed", verified=False,
                                       output=None, output_type="none", final_url=spec.start_url,
                                       session_id=spec.session_id, latency_s=latency, errors=[call_error],
                                       llm_calls=float(attempts), usd=usd_settled, evidence=evidence)
        else:
            raw_receipt = self._raw_receipt_snapshot(value)
            try:
                receipt = normalize_receipt(value, spec)
            except Exception as e:  # noqa: BLE001
                if raw_receipt is None:
                    raw_receipt = {
                        "task_id": spec.id, "site": spec.site or "", "task_kind": spec.task_kind,
                        "effect_class": spec.effect_class, "status": "failed", "verified": False,
                        "output": None, "output_type": "none", "evidence": {"requests_lost": True},
                    }
                receipt = ExecutionReceipt(task_id=spec.id, site=spec.site or "", task_kind=spec.task_kind,
                                           effect_class=spec.effect_class, status="failed", verified=False,
                                           output=None, output_type="none", final_url=spec.start_url,
                                           session_id=spec.session_id, latency_s=latency,
                                           errors=[f"invalid leaf receipt: {type(e).__name__}: {e}"],
                                           evidence={"requests_lost": True})
        audit_clean, audit_reason = self._audit_leaf_raw_receipt(raw_receipt, action, spec)
        audit_record = self._record_leaf_attempt_audit(action, spec, receipt, raw_receipt, audit_clean, audit_reason)
        self._invalidate_unreflected_call_action_params(action, receipt)
        public = receipt_public_dict(receipt)
        raw_evidence = raw_receipt.get("evidence") if isinstance(raw_receipt, dict) and isinstance(raw_receipt.get("evidence"), dict) else {}
        if raw_evidence.get("absence_verified") is True:
            def absence_safe(value: Any) -> Any:
                if isinstance(value, str):
                    return value[:200]
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    return value
                if isinstance(value, (list, tuple)):
                    cleaned_items = []
                    for item in list(value)[:20]:
                        if isinstance(item, str):
                            cleaned_items.append(item[:200])
                        elif isinstance(item, (int, float)) and not isinstance(item, bool):
                            cleaned_items.append(item)
                    return cleaned_items
                return None
            public_evidence = public.setdefault("evidence", {})
            if isinstance(public_evidence, dict):
                public_evidence["absence_verified"] = True
                for key in ("absence_target", "target_token", "target", "query", "q", "subject", "name",
                            "title", "label", "item", "slug", "upc", "sku"):
                    cleaned = absence_safe(raw_evidence.get(key))
                    if cleaned is not None:
                        public_evidence[key] = cleaned
        public["readonly_audit"] = {"clean": audit_clean, "reason": audit_reason, "attempt": audit_record["attempt"]}
        if action.type == "call_action":
            if receipt.reuse_tier == "exact":
                public["reuse_tier"] = "action_exact"
            elif receipt.reuse_tier in {"shape", "intent", "patched"}:
                public["reuse_tier"] = "action_shape"
        operator_violation = self._receipt_operator_host_violation(public)
        if operator_violation:
            self._discard_operator_crossing_receipt(public, operator_violation)
            receipt.status = "failed"
            receipt.verified = False
            receipt.output = None
            receipt.output_type = "none"
            receipt.final_url = None
            receipt.final_text = ""
            receipt.evidence = {}
            if operator_violation not in receipt.errors:
                receipt.errors.insert(0, operator_violation)
            public = receipt_public_dict(receipt)
            public["readonly_audit"] = {"clean": audit_clean, "reason": audit_reason, "attempt": audit_record["attempt"]}
            public["operator_host_violation"] = operator_violation
            public["evidence_status"] = "discarded_not_evidence"
        status = "ok" if receipt.ok else ("external" if receipt.status == "external" else "failed")
        error = self._receipt_reason(receipt)
        diagnostic_payload = None
        diagnostic_failure_class = None
        if not receipt.ok:
            diagnostic_payload, diag = self._failure_diagnostic(
                action, error, receipt=public, raw_receipt=raw_receipt, effect_class=spec.effect_class,
                task_kind=spec.task_kind, host=receipt.site or spec.site,
            )
            diagnostic_failure_class = getattr(diag, "failure_class", None)
            retry_wanted = self._should_retry_readonly(action, spec, public, diag, audit_clean=audit_clean)
            retry_reserved = bool(retry_wanted and tracker is not None and self._consume_step(tracker))
            if retry_wanted and retry_reserved:
                self._account_leaf_receipt(receipt, public)
                self._record_value_trace(
                    action, status=status, output=receipt.output, host=receipt.site or spec.site,
                    error=error, latency=latency, receipt=public, grounded=False,
                    llm_calls=float(receipt.llm_calls or 0.0), usd=float(receipt.usd or 0.0),
                    diagnostic=diagnostic_payload,
                )
                self._readonly_retries_used += 1
                self._readonly_retried_action_ids.add(action.id)
                retry_t0 = time.perf_counter()
                try:
                    retry_value = self._call_with_deadline(lambda: self._call_leaf(spec),
                                                           f"read-only retry leaf step {spec.id}", spec)
                except DeadlineExceeded:
                    raise
                except Exception as e:  # noqa: BLE001 - leaf exceptions are receipt failures
                    self._postprocess_leaf(action, spec, None, f"{type(e).__name__}: {str(e)[:240]}",
                                           time.perf_counter() - retry_t0, tracker=tracker, call_exception=e)
                else:
                    self._postprocess_leaf(action, spec, retry_value, None, time.perf_counter() - retry_t0,
                                           tracker=tracker)
                return
        leaf_output = receipt.output
        create_metadata: dict[str, Any] | None = None
        if action.type == "create_action" and receipt.ok and receipt.verified:
            declared = self._create_action_params.get(action.id) or {}
            store_key = auth.keyed(spec.site or "", spec.auth_state)
            created_sig = None
            interface_clean = False
            pinned_sig = None
            shape_key = ""
            contract_key = ""
            created = False
            try:
                contract_key = output_contract_key(spec)
                indexed = store.indexed_task(store_key, spec.task, contract_key)
                shape_key = str((indexed or {}).get("shape_key") or (indexed or {}).get("key") or "")
                shape = next((row for row in store.shapes_for(store_key) if str(row.get("key")) == shape_key), None) if shape_key else None
                slots = shape.get("slots") if isinstance(shape, dict) and isinstance(shape.get("slots"), dict) else {}
                fixed = shape.get("fixed") if isinstance(shape, dict) and isinstance(shape.get("fixed"), dict) else {}
                variable = {str(k): v for k, v in slots.items() if k not in fixed}
                all_bindings = actions_api.shape_bindings(store_key)
                contract_bindings = [row for row in all_bindings
                                     if str(row.get("contract_key") or "") == contract_key]
                if (shape and indexed and indexed.get("shape_code_sha")
                        and str(shape.get("example_task") or "").strip() == spec.task):
                    base_sig = actions_api.signature_from_shape(store_key, shape, bindings=contract_bindings)
                    if base_sig is not None:
                        pinned_sig = base_sig
                        aliases, fixed_constants, alias_error = actions_api.align_declared_params(variable, declared)
                        created_sig = actions_api.apply_param_aliases(
                            base_sig, aliases, fixed_constants, error=alias_error)
                        interface_clean = alias_error is None
                if created_sig is not None:
                    # Creation is exactly the appearance of this contract+params binding after the
                    # pre-dispatch snapshot.  Catalog rank/id visibility is not evidence: a shape outside
                    # the bounded planner catalog still exists and must not be counted as newly created.
                    prior_bindings = self._create_action_prior_bindings.get(action.id, set())
                    binding_params = self._create_action_shape_params(store_key, spec)
                    current_binding_keys = self._create_action_binding_snapshot(store_key, spec, binding_params)
                    created = bool(current_binding_keys - prior_bindings)
                    if not created:
                        created_sig = None
            except Exception:  # noqa: BLE001 - the verified receipt remains first-class evidence
                created_sig = None
            if created_sig is not None:
                public["reuse_tier"] = "action_created"
                created_action_key = str(created_sig.get("action_id") or "")
                if interface_clean:
                    created_sig["declared_params"] = copy.deepcopy(declared)
                if created_action_key:
                    self._created_action_signatures[created_action_key] = copy.deepcopy(created_sig)
                    interface_valid = (
                        interface_clean and created and receipt.ok and receipt.verified
                        and isinstance(pinned_sig, dict)
                        and actions_api.action_interface_matches_canonical(pinned_sig, created_sig)
                    )
                    if interface_valid:
                        save_interface = getattr(store, "save_action_interface", None)
                        if callable(save_interface):
                            try:
                                save_interface(store_key, shape_key, contract_key, copy.deepcopy(created_sig))
                            except Exception:  # noqa: BLE001 - interface persistence must not invalidate a verified leaf
                                pass
                create_metadata = {"action_id": created_sig.get("action_id"), "signature": created_sig}
            else:
                # No exact persisted binding means no callable action exists, regardless of leaf success.
                public["reuse_tier"] = "fresh_read"
        if spec.effect_class == "external_commit":
            operations = observed_external_operations(public)
            self._commit_operations_used += operations
            reserved = int(self._commit_reservations.get(action.id) or 0)
            if operations > reserved:
                self._commit_approvals_remaining = max(0, self._commit_approvals_remaining - (operations - reserved))
            if operations > reserved and self._approval_violation is None:
                self._approval_violation = {
                    "action_id": action.id,
                    "approved_operations": reserved,
                    "observed_operations": operations,
                    "error": (f"approval violation: external_commit leaf {action.id!r} performed "
                              f"{operations} external operation(s), exceeding the {reserved} approved/reserved"),
                }
        self._account_leaf_receipt(receipt, public)
        self._note_linked_hosts(public)
        # normalize_receipt already failed any receipt whose request audit was truncated.
        grounded = bool(receipt.ok and receipt.output is not None)
        distinct_evidence = self._note_leaf_evidence(spec, receipt) if receipt.ok else False
        if distinct_evidence:
            self._progress_counters["leaf"] += 1
        if distinct_evidence and tracker is not None:
            tracker.add_progress_credit(pending_work=self._planner_pending_after(action))
            self._sync_deadline()
        self._record_value_trace(action, status=status, output=leaf_output, host=receipt.site or spec.site,
                                 error=error, latency=latency, receipt=public, grounded=grounded,
                                 llm_calls=float(receipt.llm_calls or 0.0), usd=float(receipt.usd or 0.0),
                                 diagnostic=diagnostic_payload)
        if create_metadata is not None and action.id in self.values:
            # Action ids/signatures are audit metadata, not answer evidence, and deliberately live at
            # @<create>.action rather than anywhere under @<create>.output.
            self.values[action.id]["action"] = create_metadata

        read_key = self._read_dedupe_key(spec) if action.type != "create_action" else None
        if read_key:
            if grounded:
                self._read_receipt_cache[read_key] = {
                    "action_id": action.id,
                    "output": receipt.output,
                    "host": receipt.site or spec.site,
                    "receipt": public,
                }
            elif status != "ok":
                audit_clean_exemption = diagnostic_failure_class == "unparameterisable_action" and audit_clean
                if not audit_clean_exemption:
                    self._read_failure_fingerprints.add(read_key)

        fingerprint = self._mutation_fingerprint(spec)
        if self._is_write_spec(spec):
            # A failed write may still have partially applied, and even a successful write can
            # change page state. Never reuse pre-write read evidence afterwards.
            self._read_receipt_cache.clear()
            if receipt.ok and fingerprint:
                self._mutation_successes[fingerprint] = {
                    "action_id": action.id,
                    "output": receipt.output,
                    "host": receipt.site or spec.site,
                    "receipt": public,
                    "grounded": bool(receipt.output is not None),
                }

        if self._is_failed_mutation(spec, receipt):
            self._mutation_failure_fingerprints.add(fingerprint)
            self._lock_writes_after_failure(spec)
            self._automatic_mutation_reread(action, spec, receipt, tracker=tracker)
        else:
            self._mark_verified_readonly_reread(spec, receipt)

    def _note_leaf_evidence(self, spec: StepSpec, receipt: ExecutionReceipt) -> bool:
        """True only for evidence that adds a new page observation or missing required field.

        A verified page can legitimately be re-read with a materially different extraction, but once
        its required output fields are already covered, another read of the same URL that adds none of
        those fields is not progress. This keeps diminishing-returns extraction loops inside the
        ordinary no-progress stop without treating first-time or field-adding rereads as duplicates.
        """
        url = (receipt.final_url or spec.start_url or "").strip()
        try:
            parsed = urlparse(url)
            if parsed.scheme and parsed.netloc:
                path = parsed.path or "/"
                url = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{path}"
                if parsed.query:
                    url += "?" + parsed.query
                if parsed.fragment:
                    url += "#" + parsed.fragment
        except Exception:  # noqa: BLE001 - the exact string is still a stable fingerprint
            pass
        evidence_key = _canonical_json([url, receipt.output])
        if evidence_key in self._leaf_evidence_fingerprints:
            return False

        required = required_output_keys(self._goal_text)
        required_hits = self._leaf_required_key_hits(spec, receipt.output) if receipt.verified else set()
        already_covered = self._covered_required_output_keys(required)
        new_required = required_hits - already_covered
        entries = _coverage_field_entries(receipt.output)
        observed_pairs: dict[str, set[tuple[str | tuple[str, ...], str]]] = {key: set() for key in required_hits}
        wanted = {_normalized_field_key(key): key for key in required_hits}
        for field, subject_values in entries.items():
            required_key = wanted.get(_normalized_field_key(field))
            if required_key is not None:
                observed_pairs[required_key].update(
                    (subject, _normalized_field_key(field)) for subject, _value in subject_values
                )
        new_operand_pairs = {
            key: pairs - self._required_leaf_values.get(key, set())
            for key, pairs in observed_pairs.items()
        }
        # Coverage progress is a new subject+field operand, not a new scalar value. Equal monthly
        # amounts on distinct rows are distinct operands; conversely re-reading a changed value for
        # the same subject+field is not new coverage.
        has_new_operand_pair = any(new_operand_pairs.values())
        already_verified_url = url in self._verified_leaf_urls
        if receipt.verified:
            self._verified_leaf_urls.add(url)
            if required_hits:
                self._required_leaf_coverage[spec.id] = set(required_hits)
                for key, pairs in observed_pairs.items():
                    self._required_leaf_values.setdefault(key, set()).update(pairs)

        self._leaf_evidence_fingerprints.add(evidence_key)
        if receipt.verified and required and already_verified_url and not new_required and not has_new_operand_pair:
            return False
        return True

    def _note_linked_hosts(self, public: dict[str, Any]) -> None:
        """Hosts navigated to on a verified page become readable (never writable) in this run."""
        if public.get("ok") is not True or public.get("verified") is not True:
            return
        for url in list(public.get("visited_urls") or []) + [public.get("final_url")]:
            if isinstance(url, str) and url:
                try:
                    self._linked_hosts.add(canonical_site(url))
                except ValueError:
                    continue

    def _receipt_reason(self, receipt: ExecutionReceipt) -> str | None:
        """Best available leaf failure/abstention reason, verbatim apart from bounded truncation."""
        for err in receipt.errors:
            if isinstance(err, str) and err.strip():
                return _clip_text(err.strip(), 1200)
        evidence = receipt.evidence if isinstance(receipt.evidence, dict) else {}
        for key in ("error", "reason", "abstain_reason", "verifier_reason"):
            value = evidence.get(key)
            if isinstance(value, str) and value.strip():
                return _clip_text(value.strip(), 1200)
        if not receipt.ok and isinstance(receipt.output, str) and receipt.output.strip():
            return _clip_text(receipt.output.strip(), 1200)
        return None if receipt.ok else receipt.status

    def _read_dedupe_key(self, spec: StepSpec) -> str | None:
        """Conservative exact output-need fingerprint for a stateless read-only leaf request."""
        if spec.effect_class != "read_only" or spec.session_id or spec.task_kind == "mutate":
            return None
        if not spec.start_url:
            return None
        # Full URL including query and fragment (hash-routed pages differ only there), exact task text
        # apart from leading/trailing whitespace, and every field that changes what a verified answer means.
        return _canonical_json([
            spec.site or "",
            spec.start_url.strip(),
            spec.task_kind,
            spec.task.strip(),
            spec.output_schema or None,
            spec.postcondition or None,
            spec.answer_format or None,
            spec.auth_state or None,
        ])

    def _is_write_spec(self, spec: StepSpec) -> bool:
        return spec.task_kind == "mutate" or spec.effect_class != "read_only"

    def _write_lock_key(self, spec: StepSpec) -> str:
        return spec.session_id or f"no-session:{normalize_host(spec.site or spec.start_url) or spec.site or ''}"

    def _write_lock_reason(self, spec: StepSpec) -> str | None:
        if not self._is_write_spec(spec):
            return None
        if not self._write_locks:
            return None
        return ("write locked after a failed mutating step until a verified action-free read-only reread "
                "in the same session and a new planning turn")

    def _lock_writes_after_failure(self, spec: StepSpec) -> None:
        self._write_locks[self._write_lock_key(spec)] = {
            "failed_turn": self._turn_index,
            "reread_verified": False,
        }

    def _mark_verified_readonly_reread(self, spec: StepSpec, receipt: ExecutionReceipt) -> None:
        if spec.effect_class != "read_only" or not spec.session_id:
            return
        if not receipt.ok or receipt.script_actions:
            return
        lock = self._write_locks.get(spec.session_id)
        if lock is not None:
            lock["reread_verified"] = True

    def _unlock_writes_for_new_turn(self) -> None:
        for key, lock in list(self._write_locks.items()):
            if lock.get("reread_verified") and int(lock.get("failed_turn") or 0) < self._turn_index:
                del self._write_locks[key]

    def _available_paths(self, value: Any, prefix: str = "output", depth: int = 0) -> list[str]:
        if depth > 3:
            return [prefix + "..."]
        if isinstance(value, dict):
            out = [prefix + " (dict keys: " + ", ".join(map(str, list(value)[:12])) + ")"]
            for key, child in list(value.items())[:8]:
                if isinstance(child, (dict, list, tuple)):
                    out.extend(self._available_paths(child, f"{prefix}.{key}", depth + 1))
            return out
        if isinstance(value, (list, tuple)):
            out = [f"{prefix} (list of {len(value)})"]
            if value and isinstance(value[0], dict):
                out.extend(self._available_paths(value[0], f"{prefix}.0", depth + 1))
            return out
        return [prefix]

    def _reference_error_detail(self, error: Exception) -> str:
        roots = []
        for action_id, rec in self.values.items():
            if rec.get("status") != "ok":
                continue
            paths = "; ".join(self._available_paths(rec.get("output"), f"@{action_id}.output")[:5])
            roots.append(paths)
        available = " | ".join(roots[-4:]) or "none"
        return f"compute reference could not be resolved: {error}; available fields/paths: {available}"

    # ------------------------------------------------------------------ mutation observation

    def _mutation_fingerprint(self, spec: StepSpec) -> str | None:
        if spec.task_kind != "mutate" and spec.effect_class == "read_only":
            return None
        return json.dumps([auth.keyed(spec.site or "", spec.auth_state), spec.session_id or "",
                           spec.start_url or "", spec.task_kind, spec.effect_class,
                           " ".join(spec.task.split()).casefold()], separators=(",", ":"))

    def _is_failed_mutation(self, spec: StepSpec, receipt: ExecutionReceipt) -> bool:
        if not self._is_write_spec(spec):
            return False
        return receipt.status in ("failed", "abstained")

    def _automatic_mutation_reread(self, action: CompassAction, spec: StepSpec, receipt: ExecutionReceipt,
                                   tracker: BudgetTracker | None = None) -> None:
        if tracker is not None and not self._consume_step(tracker):
            self.errors.append("step budget exhausted before automatic mutation reread")
            return
        obs_id = self._fresh_action_id(action.id + "-reread")
        obs_task = (
            "Read the current browser page state without clicking, typing, submitting, navigating away, or otherwise "
            "mutating it. Determine whether the intended prior change appears complete, partially complete, absent, "
            "or uncertain, and report the relevant visible state. Intended prior change: " + spec.task[:1200]
        )
        obs_spec = StepSpec(task=obs_task, site=spec.site, start_url=receipt.final_url or spec.start_url,
                            id=obs_id, task_kind="extract_value", effect_class="read_only",
                            session_id=spec.session_id, auth_state=spec.auth_state, approved_commit=False,
                            max_external_operations=0)
        t0 = time.perf_counter()
        pseudo = CompassAction(type="run_step", id=obs_id, host=spec.site, start_url=obs_spec.start_url,
                               task=obs_task, task_kind="extract_value", effect_class="read_only",
                               auth_state=spec.auth_state,
                               raw={"automatic": "mutation_reread", "observes": action.id})
        scope_error = self._check_action_scope({
            "type": "run_step", "host": spec.site, "site": spec.site, "start_url": obs_spec.start_url,
            "task": obs_task, "task_kind": "extract_value", "effect_class": "read_only",
            "auth_state": spec.auth_state,
        })
        if scope_error:
            self.errors.append("mutation reread blocked by scope: " + scope_error)
            return
        try:
            value = self._call_with_deadline(lambda: self._call_leaf(obs_spec), f"mutation reread {obs_id}",
                                             obs_spec)
            raw_obs_receipt = self._raw_receipt_snapshot(value)
            obs_receipt = normalize_receipt(value, obs_spec)
            error = None
        except DeadlineExceeded:
            raise
        except Exception as e:  # noqa: BLE001
            raw_obs_receipt = None
            obs_receipt = ExecutionReceipt(task_id=obs_id, site=spec.site or "", task_kind="extract_value",
                                           effect_class="read_only", status="failed", verified=False,
                                           output=None, output_type="none", final_url=receipt.final_url or spec.start_url,
                                           session_id=spec.session_id, latency_s=time.perf_counter() - t0,
                                           errors=[f"mutation reread failed: {type(e).__name__}: {str(e)[:200]}"],
                                           evidence={"requests_lost": True})  # the reread ran; its log is gone
            error = obs_receipt.errors[0]
        audit_clean, audit_reason = self._audit_leaf_raw_receipt(raw_obs_receipt, pseudo, obs_spec)
        audit_record = self._record_leaf_attempt_audit(pseudo, obs_spec, obs_receipt, raw_obs_receipt,
                                                       audit_clean, audit_reason)
        public = receipt_public_dict(obs_receipt)
        public["readonly_audit"] = {"clean": audit_clean, "reason": audit_reason, "attempt": audit_record["attempt"]}
        self.receipts.append(public)
        self.leaf_llm_calls += float(obs_receipt.llm_calls or 0.0)
        self.leaf_usd += float(obs_receipt.usd or 0.0)
        self.leaf_usd_held += receipt_usd_held(obs_receipt)
        if obs_receipt.ok and self._note_leaf_evidence(obs_spec, obs_receipt):
            self._progress_counters["leaf"] += 1
        if obs_receipt.script_actions:
            error = (error + "; " if error else "") + "mutation reread was not action-free; its state observation is not trusted"
        status = "ok" if obs_receipt.ok and not obs_receipt.script_actions else "failed"
        if error is None and not obs_receipt.ok:
            error = _clip_text(obs_receipt.errors[0], 1200) if obs_receipt.errors else obs_receipt.status
        if status == "ok":
            self._mark_verified_readonly_reread(obs_spec, obs_receipt)
        trace = StepTrace(action_id=obs_id, action_type="run_step", status=status, latency_s=time.perf_counter() - t0,
                          host=spec.site, action=pseudo.to_dict(), receipt=public, output=obs_receipt.output,
                          error=error, automatic=True, turn_index=self._turn_index,
                          llm_calls=float(obs_receipt.llm_calls or 0.0),
                          usd=float(obs_receipt.usd or 0.0))
        self.traces.append(trace)
        self.values[obs_id] = {
            "status": status, "output": obs_receipt.output, "type": "run_step", "host": spec.site,
            "automatic": True, "observes": action.id, "verified": obs_receipt.verified,
            "final_url": public.get("final_url"), "grounded": bool(status == "ok" and obs_receipt.output is not None),
        }

    # ------------------------------------------------------------------ progress stopping

    def _progress_total(self) -> int:
        return sum(self._progress_counters.values())

    def _note_turn_no_progress(self, before: int, limit: int) -> bool:
        if self._progress_total() > before:
            self._no_progress_streak = 0
        else:
            self._no_progress_streak += 1
        return self._no_progress_streak >= max(1, int(limit))

    def _no_progress_result(self, started: float, spec: GoalSpec, repeated: CompassAction | None = None) -> CompassResult:
        metadata = {"no_progress": {
            "consecutive_turns": self._no_progress_streak,
            "no_progress_turns": spec.no_progress_turns,
        }}
        if repeated is not None:
            metadata["no_progress"]["repeated_action_type"] = repeated.type
        reason = self._last_finish_refusal_reason or "no progress"
        return self._make_result(status="abstained", result=None, reason=reason,
                                 latency_s=time.perf_counter() - started, metadata=metadata)

    def _normalized_action_param(self, value: Any) -> Any:
        if isinstance(value, dict):
            if set(value) == {"$ref"} and isinstance(value.get("$ref"), str):
                token = value["$ref"].strip().lstrip("@")
                parts = token.split(".")
                return {"$ref": "@*" + ("." + ".".join(parts[1:]) if len(parts) > 1 else "")}
            return {str(k): self._normalized_action_param(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
        if isinstance(value, (list, tuple)):
            return [self._normalized_action_param(v) for v in value]
        if isinstance(value, str):
            text = " ".join(value.split()).casefold()
            exact = _REF_EXACT_RE.match(text)
            if exact:
                parts = exact.group(1).split(".")
                return "@*" + ("." + ".".join(parts[1:]) if len(parts) > 1 else "")
            def repl(match: re.Match) -> str:
                parts = match.group(1).split(".")
                return "{{*" + ("." + ".".join(parts[1:]) if len(parts) > 1 else "") + "}}"
            return _REF_TEMPLATE_RE.sub(repl, text)
        return value

    def _action_fingerprint(self, action: CompassAction) -> str:
        payload = action.to_dict()
        for key in ("id", "depends_on", "raw"):
            payload.pop(key, None)
        return _canonical_json(self._normalized_action_param(payload))

    def _repeated_failed_action(self, actions: list[CompassAction]) -> CompassAction | None:
        for action in actions:
            if action.type in TERMINAL_ACTIONS:
                continue
            if self._action_failure_counts.get(self._action_fingerprint(action), 0) >= 2:
                return action
        return None

    # ------------------------------------------------------------------ terminal actions

    def _has_active_trace(self, action_id: str) -> bool:
        """Whether the newest trace for an id is active evidence rather than discarded replay output."""
        traces = [trace for trace in self.traces if trace.action_id == action_id]
        return bool(traces) and not self._trace_is_discarded(traces[-1])

    def _available_finish_refs(self) -> list[str]:
        refs: list[str] = []
        for action_id, rec in reversed(list(self.values.items())):
            if rec.get("status") != "ok" or not self._has_active_trace(action_id):
                continue
            typ = rec.get("type")
            if typ in LEAF_ACTION_TYPES and rec.get("verified") is True:
                refs.append(f"@{action_id}.output")
            elif typ == "compute" and rec.get("grounded") is True:
                refs.append(f"@{action_id}.output")
            if len(refs) >= 8:
                break
        return refs

    def _finish_refusal(self, action: CompassAction, reason: str, kind: str, *,
                        bad_paths: list[str] | None = None,
                        bad_sources: list[str] | None = None,
                        has_ok_leaf: bool = True,
                        subject_mismatch: tuple[str, str, str] | None = None,
                        allow_repair: bool = True) -> CompassResult | None:
        diag = diagnostics.diagnose_finish_refusal(
            kind,
            reason,
            bad_paths=bad_paths,
            bad_sources=bad_sources,
            available_refs=self._available_finish_refs(),
            has_ok_leaf=has_ok_leaf,
            subject_mismatch=subject_mismatch,
        )
        diagnostic = self._note_diagnostic(diag)
        self._record_simple_trace(action, "failed", error=reason, diagnostic=diagnostic)
        self._last_finish_refusal_reason = reason
        previous_progress_mark = self._finish_refusal_progress_mark
        fp = _canonical_json({
            "result": action.result,
            "sources": sorted({str(source) for source in action.sources}),
        })
        current_progress = self._progress_total()
        repeated_identical = fp == self._last_refused_finish_fp and current_progress == previous_progress_mark
        self._finish_refusal_progress_mark = current_progress
        can_repair = (
            allow_repair
            and not repeated_identical
            and self._finish_repair_attempts < self._max_finish_repairs
            and not self._time_expired()
        )
        self._last_refused_finish_fp = fp
        if can_repair:
            self._finish_repair_attempts += 1
            return None
        return self._make_result(status="abstained", result=None, reason=reason)

    def _execute_terminal(self, action: CompassAction, *, allow_finish_repair: bool = True) -> CompassResult | None:
        if action.type == "request_approval":
            reason = action.reason or "external commit approval is required"
            self._record_simple_trace(action, "ok", output={"approval_required": True}, error=None)
            return self._make_result(status="approval_required", result=None, reason=reason)
        if action.type == "abstain":
            reason = action.reason or "evidence was unavailable, blocked, external, or insufficient"
            try:
                result = self._resolve_refs(action.result)
            except ResolutionError as e:
                result = None
                withhold_reason = f"abstain result withheld: payload reference could not be resolved: {e}"
            else:
                withhold_reason = None

            absence_sources = set(action.sources)
            wants_not_found = (
                "not found" in reason.casefold()
                or (isinstance(result, dict) and result.get("found") is False)
            )
            if withhold_reason is None and result is not None:
                provenance, bad_paths = self._provenance_detail(action.result, finish_sources=absence_sources)
                if provenance != "grounded":
                    detail = ", ".join(bad_paths[:6]) or "$"
                    withhold_reason = ("abstain result withheld: payload is ungrounded in active verified evidence at "
                                       + detail)
                else:
                    subject_mismatch = self._finish_subject_mismatch(action.result)
                    if subject_mismatch is not None:
                        result_path, reference_path, subject = subject_mismatch
                        withhold_reason = (f"abstain result withheld: payload reference at {result_path} uses subject "
                                           f"container {subject!r} in {reference_path!r}, which is not the requested subject")
            if withhold_reason is None and wants_not_found and not self._target_specific_absence_evidence(absence_sources):
                withhold_reason = "abstain result withheld: not_found requires verified target-specific absence evidence"

            if withhold_reason is not None:
                self._record_simple_trace(action, "failed", error=withhold_reason)
                return self._make_result(status="abstained", result=None, reason=withhold_reason)
            status = "not_found" if wants_not_found else "abstained"
            self._record_value_trace(action, status="ok", output=result)
            return self._make_result(status=status, result=result, reason=reason)

        # finish: resolve references, then require field-level provenance. A verified receipt
        # somewhere else in the run is not enough: each final value must structurally reference
        # verified leaf output or a compute derived from it.
        self._require_time("finish action")
        ok_leaf = [r for r in self.receipts if r.get("ok") is True and r.get("verified") is True]
        try:
            result = self._resolve_refs(action.result)
        except ResolutionError as e:
            reason = f"finish result reference could not be resolved: {e}"
            return self._finish_refusal(action, reason, "resolution_error", has_ok_leaf=bool(ok_leaf),
                                       allow_repair=allow_finish_repair)
        if not ok_leaf:
            reason = "finish refused: no successful verified leaf receipt grounds the answer"
            return self._finish_refusal(action, reason, "no_ok_leaf", has_ok_leaf=False,
                                        allow_repair=allow_finish_repair)
        provenance, bad_paths = self._provenance_detail(action.result, finish_sources=set(action.sources))
        if provenance != "grounded":
            detail = ", ".join(bad_paths[:6]) or "$"
            reason = ("finish refused: final result contains literal or ungrounded values at " + detail +
                      "; use references to verified leaf output or grounded compute results")
            return self._finish_refusal(action, reason, "ungrounded_literal", bad_paths=bad_paths,
                                        has_ok_leaf=bool(ok_leaf), allow_repair=allow_finish_repair)
        subject_mismatch = self._finish_subject_mismatch(action.result)
        if subject_mismatch is not None:
            result_path, reference_path, subject = subject_mismatch
            reason = (f"finish refused: final reference at {result_path} uses subject container {subject!r} "
                      f"in {reference_path!r}, which is not the requested subject")
            return self._finish_refusal(action, reason, "subject_mismatch", subject_mismatch=subject_mismatch,
                                        has_ok_leaf=bool(ok_leaf), allow_repair=allow_finish_repair)
        bad_sources = []
        for source in action.sources:
            rec = self.values.get(source)
            if rec is None or rec.get("status") != "ok":
                bad_sources.append(source)
        if bad_sources:
            reason = "finish sources are missing or unsuccessful: " + ", ".join(bad_sources)
            return self._finish_refusal(action, reason, "bad_sources", bad_sources=bad_sources,
                                        has_ok_leaf=bool(ok_leaf), allow_repair=allow_finish_repair)
        self._record_value_trace(action, status="ok", output=result, grounded=True)
        return self._make_result(status="completed", result=_jsonable(result), reason=action.reason)

    # ------------------------------------------------------------------ provenance

    def _reference_is_grounded(self, token: str) -> bool:
        parts = token.strip().lstrip("@").split(".")
        if not parts or not parts[0]:
            return False
        rec = self.values.get(parts[0])
        if rec is None or rec.get("status") != "ok":
            return False
        path = parts[1:]
        if "provenance" in rec:
            # Compute results carry per-path provenance: only the referenced path must be grounded.
            output = rec.get("output")
            if path and path[0] in ("output", "result", "value"):
                path = path[1:]
            elif path and not ((isinstance(output, dict) and path[0] in output)
                               or (isinstance(output, (list, tuple)) and path[0].isdigit())):
                return False  # record metadata (status/host/...) is never evidence
            return _shape_grounded(_shape_at(rec["provenance"], path))
        if rec.get("grounded") is not True:
            return False
        try:
            if self._resolve_reference(token) is None:
                return False
        except ResolutionError:
            return False
        if not path:
            return True
        first = path[0]
        if first == "action":
            return False  # create_action ids/signatures are non-evidence metadata
        if first in ("output", "result", "value"):
            return True
        output = rec.get("output")
        if isinstance(output, dict) and first in output:
            return True
        if isinstance(output, (list, tuple)) and first.isdigit():
            return True
        return False

    def _reference_token(self, value: Any) -> str | None:
        if isinstance(value, dict) and set(value) == {"$ref"} and isinstance(value.get("$ref"), str):
            return value["$ref"]
        if not isinstance(value, str):
            return None
        text = value.strip()
        exact = _REF_EXACT_RE.match(text)
        if exact:
            return exact.group(1)
        templated = _REF_FULL_TEMPLATE_RE.match(text)
        if templated:
            return templated.group(1)
        return None

    def _false_flag_key(self, path: str) -> bool:
        final = path.rsplit(".", 1)[-1].split("[", 1)[0]
        tokens = {part for part in re.split(r"[^a-z0-9]+", final.casefold()) if part}
        return bool(tokens & {"found", "exists", "present"})

    @staticmethod
    def _verified_absence_output(output: Any, status: str = "", evidence: dict[str, Any] | None = None) -> bool:
        """A verified empty extraction, explicit not-found receipt, or structured absence verdict."""
        if isinstance(evidence, dict) and evidence.get("absence_verified") is True:
            return True
        normalized_status = str(status or "").strip().casefold().replace("_", " ")
        if normalized_status in {"not found", "absent"}:
            return True
        if isinstance(output, list) and not output:
            return True
        if isinstance(output, dict):
            output_status = str(output.get("status") or "").strip().casefold().replace("_", " ")
            if output_status in {"not found", "absent"}:
                return True
            if output.get("found") is False or output.get("exists") is False:
                return True
            for key in ("records", "items", "results"):
                if isinstance(output.get(key), list) and not output[key]:
                    return True
        return False

    @staticmethod
    def _trace_is_discarded(trace: StepTrace) -> bool:
        action = trace.action if isinstance(trace.action, dict) else {}
        receipt = trace.receipt if isinstance(trace.receipt, dict) else {}
        return bool(
            action.get("replay_discarded")
            or receipt.get("not_evidence")
            or receipt.get("evidence_status") == "discarded_not_evidence"
        )

    def _active_leaf_evidence(self, sources: frozenset[str] | set[str] | None = None) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        """Latest active verified leaf receipt per action id, never discarded replay evidence."""
        wanted = set(sources) if sources is not None else None
        latest: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
        order: list[str] = []
        for trace in self.traces:
            if wanted is not None and trace.action_id not in wanted:
                continue
            if self._trace_is_discarded(trace) or not isinstance(trace.action, dict):
                continue
            if trace.action.get("type") not in LEAF_ACTION_TYPES:
                continue
            if trace.action_id not in latest:
                order.append(trace.action_id)
            receipt = trace.receipt if isinstance(trace.receipt, dict) else {"output": trace.output}
            latest[trace.action_id] = (trace.action, receipt)
        if wanted is not None:
            order = [source for source in sources if source in latest]
        out = []
        for action_id in order:
            action, receipt = latest[action_id]
            if receipt.get("ok") is True and receipt.get("verified") is True:
                out.append((action, receipt))
        return out

    def _cited_leaf_evidence(self, sources: frozenset[str] | set[str] | None) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        """(leaf action, public receipt) pairs explicitly cited by finish."""
        if not sources:
            return []
        return self._active_leaf_evidence(sources)

    @staticmethod
    def _target_text_matches(target: str, text: str) -> bool:
        if re.search(r"(?<!\w)" + re.escape(target) + r"(?!\w)", text):
            return True
        parts = re.findall(r"[a-z0-9]+", target.casefold())
        if not parts:
            return False
        needle = "-".join(parts)
        haystack = "-".join(re.findall(r"[a-z0-9]+", text.casefold()))
        return bool(needle and re.search(r"(?<![a-z0-9])" + re.escape(needle) + r"(?![a-z0-9])", haystack))

    def _finish_target_phrases(self) -> set[str]:
        """The target entity phrases requested by the goal itself.

        Receipt identities are deliberately not unioned in here: a positive receipt about B is not
        evidence that an empty search for B says anything about the different goal target A.
        """
        targets: set[str] = set()
        for _delimiter, quoted in re.findall(r"(['\"])(.*?)\1", self._goal_text):
            if quoted.strip():
                targets.add(quoted.strip())
        if targets:
            return targets
        leading_stopwords = {
            "a", "an", "and", "are", "as", "at", "be", "by", "does", "do", "find", "for", "from",
            "in", "is", "it", "of", "on", "open", "or", "return", "the", "to", "what", "which", "with",
        }
        for phrase in re.findall(r"\b[A-Z][\w-]*(?:\s+[A-Z][\w-]*)*\b", self._goal_text):
            words = phrase.strip().split()
            while words and words[0].casefold() in leading_stopwords:
                words.pop(0)
            cleaned = " ".join(words).strip()
            if cleaned and cleaned.casefold() not in {"json", "url"}:
                targets.add(cleaned)
        return targets

    def _target_specific_absence_evidence(self, sources: frozenset[str] | set[str] | None) -> bool:
        cited = self._cited_leaf_evidence(sources)
        targets = set(self._finish_target_phrases())
        stopwords = {
            "a", "an", "and", "are", "as", "at", "be", "bool", "by", "does", "do", "exist", "exists",
            "find", "for", "from", "in", "is", "it", "json", "keys", "of", "on", "or", "return", "the", "to",
            "what", "which", "with",
        }
        if not targets:
            # Single-word generic goals ("does the item exist?") have no explicit identity phrase.
            # Use their tokens only as a fallback. Once a specific phrase such as "Product A" is
            # known, a shared generic word ("product") must never make Product B absence evidence
            # count as Product A absence evidence.
            targets.update(token for token in re.findall(r"[a-z][a-z0-9-]+", self._goal_text.casefold())
                           if token not in stopwords and len(token) >= 3)
        if not targets:
            return False
        def normalized_phrase(value: Any) -> str:
            return "-".join(re.findall(r"[a-z0-9]+", str(value or "").casefold()))

        def scalar_values(value: Any):
            if isinstance(value, dict):
                for child in value.values():
                    yield from scalar_values(child)
            elif isinstance(value, (list, tuple)):
                for child in value:
                    yield from scalar_values(child)
            elif isinstance(value, (str, int, float)) and not isinstance(value, bool):
                yield str(value)

        for action, receipt in cited:
            output = receipt.get("output")
            evidence = dict(receipt.get("evidence") or {}) if isinstance(receipt.get("evidence"), dict) else {}
            raw_contract = receipt.get("raw_contract") if isinstance(receipt.get("raw_contract"), dict) else {}
            if isinstance(raw_contract.get("evidence"), dict):
                evidence.update(raw_contract["evidence"])
            if not self._verified_absence_output(output, str(receipt.get("status") or ""), evidence):
                continue
            structured = list(scalar_values(action.get("params") or {}))
            target_keys = ("query", "q", "target", "subject", "name", "title", "label", "item", "slug", "upc", "sku")
            if isinstance(output, dict):
                for key in target_keys:
                    structured.extend(scalar_values(output.get(key)))
            evidence_targets = []
            if evidence.get("absence_verified") is True:
                for key in ("absence_target", "target_token", *target_keys):
                    evidence_targets.extend(scalar_values(evidence.get(key)))
                structured.extend(evidence_targets)
            if evidence.get("absence_verified") is True and evidence_targets:
                # A structured absence verdict is target-specific. If it names a different target,
                # task/URL context cannot launder it into absence evidence for this goal target.
                if any(normalized_phrase(value) == normalized_phrase(target)
                       for value in evidence_targets for target in targets):
                    return True
                continue
            exact_match = any(normalized_phrase(value) == normalized_phrase(target)
                              for value in structured for target in targets)
            if exact_match:
                return True
            context = " ".join(str(x or "") for x in (action.get("task"), action.get("start_url"), receipt.get("final_url")))
            if any(self._target_text_matches(target, context) for target in targets):
                return True
        return False

    def _literal_false_allowed(self, path: str, sources: frozenset[str] | set[str] | None = None) -> bool:
        return self._false_flag_key(path) and self._target_specific_absence_evidence(sources)

    @staticmethod
    def _reference_value_path_parts(token: str) -> list[str]:
        parts = token.strip().lstrip("@").split(".")
        if not parts or not parts[0]:
            return []
        parts = parts[1:]
        if parts and parts[0] in ("output", "result", "value"):
            parts = parts[1:]
        return parts

    def _subject_mismatch_in_path_parts(self, parts: list[str]) -> str | None:
        """A non-structural container in a terminal value path must be the subject named by the goal."""
        if len(parts) < 2:
            return None
        for part in parts[:-1]:
            if re.fullmatch(r"-?\d+", part):
                continue
            normalized = _normalized_field_key(part)
            if normalized in _SUBJECT_STRUCTURAL_KEYS:
                continue
            if not _subject_key_in_text(part, self._goal_text):
                return part
        return None

    def _finish_reference_subject_mismatch(self, token: str) -> tuple[str, str] | None:
        """Subject mismatch at the originating receipt, followed back through computes."""
        candidates: list[tuple[str, list[str]]] = []
        token_parts = token.strip().lstrip("@").split(".")
        root_rec = self.values.get(token_parts[0]) if token_parts and token_parts[0] else None
        direct_parts = self._reference_value_path_parts(token)
        # Wrapper keys introduced by a compute (for example ``details.price``) are output shaping,
        # not evidence identity.  Only a direct leaf receipt may be inspected at its reference path;
        # compute references are checked at the receipt-origin paths below.
        if direct_parts and isinstance(root_rec, dict) and root_rec.get("receipt_origin"):
            candidates.append((".".join(direct_parts), direct_parts))
        try:
            origin_paths = self._reference_origin_paths(token)
        except Exception:  # noqa: BLE001 - subject evidence fails closed only when no path is available
            origin_paths = None
        for origin in sorted(origin_paths or []):
            parts = origin.split(".")
            if len(parts) > 1:
                candidates.append((origin, parts[1:]))
        seen = set()
        for display, parts in candidates:
            key = tuple(parts)
            if key in seen:
                continue
            seen.add(key)
            mismatch = self._subject_mismatch_in_path_parts(parts)
            if mismatch is not None:
                return display, mismatch
        return None

    def _finish_subject_mismatch(self, value: Any, path: str = "$") -> tuple[str, str, str] | None:
        token = self._reference_token(value)
        if token is not None:
            mismatch = self._finish_reference_subject_mismatch(token)
            if mismatch is not None:
                reference_path, subject = mismatch
                return path, reference_path, subject
            return None
        if isinstance(value, dict):
            for key, child in value.items():
                found = self._finish_subject_mismatch(child, f"{path}.{key}")
                if found is not None:
                    return found
        elif isinstance(value, (list, tuple)):
            for index, child in enumerate(value):
                found = self._finish_subject_mismatch(child, f"{path}[{index}]")
                if found is not None:
                    return found
        return None

    def _provenance_detail(self, value: Any, path: str = "$",
                           finish_sources: frozenset[str] | set[str] | None = None,
                           allow_absence_literals: bool = True) -> tuple[str, list[str]]:
        """Classify a planner JSON value as grounded, constant, mixed, or unsupported.

        Only structural references count. A copied literal is never provenance, even if it happens
        to match page evidence. Dict keys are request shape/labels and are not treated as values.
        """
        token = self._reference_token(value)
        if token is not None:
            if self._reference_is_grounded(token):
                return "grounded", []
            return "unsupported", [path]
        if isinstance(value, dict):
            if not value:
                return "constant", [path]
            kinds: list[str] = []
            bad: list[str] = []
            for key, child in value.items():
                kind, child_bad = self._provenance_detail(
                    child, f"{path}.{key}", finish_sources, allow_absence_literals)
                kinds.append(kind)
                bad.extend(child_bad)
        elif isinstance(value, (list, tuple)):
            if not value:
                return "constant", [path]
            kinds = []
            bad = []
            for i, child in enumerate(value):
                kind, child_bad = self._provenance_detail(
                    child, f"{path}[{i}]", finish_sources, allow_absence_literals)
                kinds.append(kind)
                bad.extend(child_bad)
        else:
            if value is None and allow_absence_literals and self._target_specific_absence_evidence(finish_sources):
                return "grounded", []
            if value is False and allow_absence_literals and self._literal_false_allowed(path, finish_sources):
                return "grounded", []
            return "constant", [path]

        if all(kind == "grounded" for kind in kinds):
            return "grounded", []
        if any(kind == "grounded" for kind in kinds):
            return "mixed", bad
        if any(kind in ("unsupported", "mixed") for kind in kinds):
            return "unsupported", bad
        return "constant", bad

    def _reference_origin_shape(self, token: str) -> Any:
        """Per-path receipt-origin shape for a reference, transitively through compute aliases."""
        parts = token.strip().lstrip("@").split(".")
        if not parts or not parts[0]:
            return None
        action_id = parts[0]
        path = list(parts[1:])
        if path and path[0] in ("output", "result", "value"):
            path = path[1:]
        root_rec = self.values.get(action_id) or {}
        if root_rec.get("receipt_origin"):
            try:
                value = self._resolve_reference(token)
            except ResolutionError:
                return None
            return _origin_shape_from_value(value, [str(root_rec["receipt_origin"]), *path])
        if "origin_shape" in root_rec:
            return _origin_shape_at(root_rec.get("origin_shape"), path)
        origin_paths = root_rec.get("origin_paths")
        if isinstance(origin_paths, dict):
            key = ".".join(path)
            if key in origin_paths:
                value = origin_paths[key]
                return None if value is None else frozenset(str(x) for x in value if isinstance(x, str) and x)
            return None
        return frozenset()

    def _reference_origin_paths(self, token: str) -> set[str] | None:
        """Flattened original receipt-origin paths for a reference, or None when unknown."""
        return _flatten_origin_shape(self._reference_origin_shape(token))

    def _planner_input_origin_shape(self, value: Any) -> Any:
        """Origin shape of a planner-supplied compute input, preserving literal container structure."""
        token = self._reference_token(value)
        if token is not None:
            return self._reference_origin_shape(token)
        if isinstance(value, dict):
            return {str(key): self._planner_input_origin_shape(child) for key, child in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._planner_input_origin_shape(child) for child in value]
        return frozenset()

    @staticmethod
    def _flatten_origin_shape(shape: Any) -> set[str] | None:
        if shape is None:
            return None
        if isinstance(shape, (set, frozenset)):
            return set(shape)
        if isinstance(shape, dict):
            out: set[str] = set()
            for child in shape.values():
                flat = CompassEngine._flatten_origin_shape(child)
                if flat is None:
                    return None
                out.update(flat)
            return out
        if isinstance(shape, list):
            out = set()
            for child in shape:
                flat = CompassEngine._flatten_origin_shape(child)
                if flat is None:
                    return None
                out.update(flat)
            return out
        return None

    @classmethod
    def _flatten_origin_paths(cls, shape: Any) -> dict[str, list[str] | None]:
        out: dict[str, list[str] | None] = {}
        def walk(node: Any, path: str) -> None:
            flat = cls._flatten_origin_shape(node)
            out[path] = None if flat is None else sorted(flat)
            if isinstance(node, dict):
                for key, child in node.items():
                    walk(child, f"{path}.{key}" if path else str(key))
            elif isinstance(node, list):
                for index, child in enumerate(node):
                    walk(child, f"{path}.{index}" if path else str(index))
        walk(shape, "")
        return out

    def _expression_origin_shape(self, node: ast.AST, origins: dict[str, Any], inputs: dict[str, Any]) -> Any:
        return _OriginEvaluator(origins, inputs).shape(node)

    def _canonical_origin_path(self, path: str) -> str:
        """Resolve negative list indices in one receipt-origin path to absolute positions."""
        parts = str(path).split(".")
        if not parts or not parts[0]:
            return str(path)
        rec = self.values.get(parts[0]) or {}
        cur = rec.get("output")
        out = [parts[0]]
        for part in parts[1:]:
            if isinstance(cur, (list, tuple)):
                try:
                    index = int(part)
                except (TypeError, ValueError):
                    out.append(part)
                    cur = None
                    continue
                if index < 0:
                    index += len(cur)
                out.append(str(index))
                if 0 <= index < len(cur):
                    cur = cur[index]
                else:
                    cur = None
            elif isinstance(cur, dict) and part in cur:
                out.append(part)
                cur = cur[part]
            else:
                out.append(part)
                cur = None
        return ".".join(out)

    def _origin_value_chain(self, path: str) -> tuple[list[dict[str, Any]], str] | None:
        """Return dict ancestors and the root id for a canonical origin path."""
        canonical = self._canonical_origin_path(path)
        parts = canonical.split(".")
        if not parts or not parts[0]:
            return None
        rec = self.values.get(parts[0]) or {}
        cur = rec.get("output")
        ancestors = [cur] if isinstance(cur, dict) else []
        for part in parts[1:]:
            if isinstance(cur, dict):
                if part not in cur:
                    return None
                cur = cur[part]
            elif isinstance(cur, (list, tuple)):
                try:
                    index = int(part)
                    cur = cur[index]
                except (TypeError, ValueError, IndexError):
                    return None
            else:
                return None
            if isinstance(cur, dict):
                ancestors.append(cur)
        return ancestors, parts[0]

    @staticmethod
    def _identity_texts(record: dict[str, Any]) -> set[str]:
        """Exact direct identity/label-field spellings in one record."""
        out = set()
        for key in ("id", "name", "title", "label", "item", "slug", "upc", "sku", "category"):
            value = record.get(key)
            if isinstance(value, (str, int, float)) and not isinstance(value, bool) and str(value):
                out.add(str(value))
        return out

    def _origin_label_bound(self, paths: frozenset[str] | set[str], label: str,
                            peer_paths: frozenset[str] | set[str] | None = None,
                            contestant_labels: frozenset[str] | set[str] | None = None) -> bool:
        """Whether every compared operand is demonstrably about ``label``.

        Strong evidence is exact equality in an identity/label field of the record containing the
        operand.  When such a record identity is itself one of the goal's contestant labels, it is
        authoritative: a sibling row or the leaf's broader task text cannot rebind that operand to a
        different contestant.  Aggregates whose rows are not themselves contestants (for example a
        category-specific listing of books) may still fall back to the source leaf's target context,
        but only when the two compared operands come from distinct source leaves.
        """
        canonical_paths = {self._canonical_origin_path(path) for path in paths if isinstance(path, str) and path}
        if not canonical_paths:
            return False
        per_path_labels: list[set[str]] = []
        roots = set()
        for path in canonical_paths:
            chain = self._origin_value_chain(path)
            if chain is None:
                return False
            ancestors, root = chain
            roots.add(root)
            labels = set()
            for record in ancestors:
                labels.update(self._identity_texts(record))
            per_path_labels.append(labels)
        if per_path_labels and all(label in labels for labels in per_path_labels):
            return True

        def in_goal_text(value: str) -> bool:
            return bool(re.search(r"(?<!\w)" + re.escape(value) + r"(?!\w)", self._goal_text))

        contestants = {str(candidate) for candidate in (contestant_labels or set())}
        contestant_casefold = {candidate.casefold() for candidate in contestants}
        if contestants:
            row_identities_are_contestants = any(
                bool(identity) and str(identity).casefold() in contestant_casefold
                for labels in per_path_labels
                for identity in labels
            )
        else:
            row_identities_are_contestants = any(
                bool(identity) and in_goal_text(identity)
                for labels in per_path_labels
                for identity in labels
            )
        if row_identities_are_contestants:
            return False
        if len(roots) != 1:
            return False
        if peer_paths is not None:
            canonical_peer_paths = {
                self._canonical_origin_path(path) for path in peer_paths if isinstance(path, str) and path
            }
            peer_roots = set()
            for path in canonical_peer_paths:
                chain = self._origin_value_chain(path)
                if chain is None:
                    return False
                peer_roots.add(chain[1])
            if roots & peer_roots:
                return False
        root = next(iter(roots))
        rec = self.values.get(root) or {}
        trace = next((t for t in self.traces if t.action_id == root), None)
        task = ""
        start_url = str(rec.get("final_url") or "")
        if trace is not None and isinstance(trace.action, dict):
            task = str(trace.action.get("task") or "")
            start_url = str(trace.action.get("start_url") or start_url)
        url_path = _url_path_text(start_url)
        if contestants:
            # Task/URL context is evidence only for a single-entity receipt.  If the leaf text
            # names both contestants, a bare aggregate could just as easily have come from either
            # entity; overlapping nested labels count only their most specific phrase (so a
            # "Black Tea" page is not also evidence for a separate "Tea" contestant).
            matched = (_specific_label_matches(contestants, task)
                       | _specific_label_matches(contestants, url_path))
            return label in matched and len(matched) == 1
        return bool(_label_core_spans(label, task) or _label_core_spans(label, url_path))

    def _compute_provenance(self, action: CompassAction, resolved_inputs: dict[str, Any]) -> Any:
        """Per-output-path provenance of a compute result (see ``_ProvenanceEvaluator``).

        Constants may appear as operands, but cannot be the whole evidence chain. Every supplied
        non-constant input must itself be grounded. Literal dicts/lists in the expression get
        provenance per key/element and a conditional uses only its evaluated branch, so a record
        mixing a receipt-derived field and a planner literal grounds only the derived field. Anything
        that cannot be established is ungrounded ("U").
        """
        used_names = _expression_input_names(action.expression or "")
        if not used_names or not isinstance(action.inputs, dict):
            return "U", None
        names: dict[str, str] = {}
        origins: dict[str, Any] = {}
        for name, raw_value in action.inputs.items():
            # Finish-time false absence exceptions are answer-shape allowances, not evidence.
            # A planner-supplied compute input is therefore grounded only by a structural reference
            # whose own provenance reaches a verified receipt.
            kind, _bad = self._provenance_detail(raw_value, f"$.{name}", allow_absence_literals=False)
            if kind not in ("grounded", "constant"):
                return "U", None
            names[name] = "G" if kind == "grounded" else "C"
            origins[name] = self._planner_input_origin_shape(raw_value)
        try:
            tree = ast.parse(action.expression or "", mode="eval")
            evaluator = _ProvenanceEvaluator(
                names, resolved_inputs, goal_text=self._goal_text, input_origins=origins,
                label_binding=self._origin_label_bound, origin_canonicalizer=self._canonical_origin_path,
            )
            return evaluator.shape(tree), self._expression_origin_shape(tree, origins, resolved_inputs)
        except Exception:  # noqa: BLE001 - unknown provenance fails closed
            return "U", None

    # ------------------------------------------------------------------ references, traces, result

    def _resolve_refs(self, value: Any) -> Any:
        if isinstance(value, dict):
            if set(value) == {"$ref"} and isinstance(value.get("$ref"), str):
                return self._resolve_reference(value["$ref"])
            return {k: self._resolve_refs(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._resolve_refs(x) for x in value]
        if not isinstance(value, str):
            return value
        exact = _REF_EXACT_RE.match(value.strip())
        if exact:
            return self._resolve_reference(exact.group(1))

        def repl(match: re.Match) -> str:
            resolved = self._resolve_reference(match.group(1))
            if isinstance(resolved, str):
                return resolved
            return json.dumps(resolved, ensure_ascii=False, separators=(",", ":"))

        if "{{" in value:
            return _REF_TEMPLATE_RE.sub(repl, value)
        return value

    def _resolve_reference(self, token: str) -> Any:
        token = token.strip().lstrip("@")
        if not token:
            raise ResolutionError("empty reference")
        parts = token.split(".")
        action_id = parts[0]
        rec = self.values.get(action_id)
        if rec is None:
            raise ResolutionError(f"unknown action reference {action_id!r}")
        if rec.get("status") != "ok":
            raise ResolutionError(f"reference {action_id!r} did not complete successfully")
        path = parts[1:]
        if path and path[0] in ("output", "result", "value"):
            base = rec.get("output")
            path = path[1:]
        elif path:
            output = rec.get("output")
            # Metadata such as final_url/host/status is addressable too; output keys win when both exist.
            if path[0] in rec and not (isinstance(output, dict) and path[0] in output):
                base = rec
            else:
                base = output
        else:
            base = rec.get("output")
            if base is None:
                base = {k: rec.get(k) for k in ("type", "status", "host") if rec.get(k) is not None}
        cur = base
        for part in path:
            if isinstance(cur, dict):
                if part not in cur:
                    raise ResolutionError(f"reference path {token!r} missing key {part!r}")
                cur = cur[part]
            elif isinstance(cur, (list, tuple)):
                try:
                    cur = cur[int(part)]
                except (ValueError, IndexError) as e:
                    raise ResolutionError(f"reference path {token!r} has invalid list index {part!r}") from e
            else:
                raise ResolutionError(f"reference path {token!r} cannot access {part!r} on {type(cur).__name__}")
        return cur

    def _record_value_trace(self, action: CompassAction, *, status: str, output: Any = None,
                            host: str | None = None, error: str | None = None, latency: float = 0.0,
                            receipt: dict | None = None, grounded: bool = False, reused: bool = False,
                            llm_calls: float = 0.0, usd: float = 0.0,
                            diagnostic: dict[str, Any] | None = None) -> None:
        trace = StepTrace(action_id=action.id, action_type=action.type, status=status, latency_s=latency,
                          host=host or normalize_host(action.host or action.site or action.start_url),
                          action=action.to_dict(), receipt=receipt, output=output, error=error,
                          automatic=bool(action.raw.get("automatic")), turn_index=self._turn_index,
                          reused=reused, llm_calls=llm_calls, usd=usd, diagnostic=diagnostic)
        self.traces.append(trace)
        self._planner_batch_work_ids.discard(action.id)
        record = {"status": status, "output": output, "type": action.type,
                  "host": trace.host, "error": error, "grounded": bool(grounded and status == "ok")}
        if receipt:
            record["receipt_origin"] = receipt.get("task_id") or _canonical_json([receipt.get("final_url"), receipt.get("output")])
            record.update({
                "final_url": receipt.get("final_url"),
                "verified": receipt.get("verified"),
                "receipt_status": receipt.get("status"),
            })
        self.values[action.id] = record
        dependency_skip = status == "skipped" and error and "dependenc" in error.casefold()
        if (action.type not in TERMINAL_ACTIONS and status != "ok" and not dependency_skip
                and not action.raw.get("automatic")):
            key = self._action_fingerprint(action)
            self._action_failure_counts[key] = self._action_failure_counts.get(key, 0) + 1

    def _record_simple_trace(self, action: CompassAction, status: str, *, output: Any = None,
                             error: str | None = None, host: str | None = None, latency: float = 0.0,
                             diagnostic: dict[str, Any] | None = None) -> None:
        self._record_value_trace(action, status=status, output=output, host=host, error=error, latency=latency,
                                 diagnostic=diagnostic)

    def _make_result(self, *, status: str, result: Any = None, reason: str | None = None,
                     latency_s: float = 0.0, metadata: dict | None = None,
                     errors: list[str] | None = None) -> CompassResult:
        if self._approval_violation is not None and status == "completed":
            status = "failed"
            result = None
            reason = str(self._approval_violation.get("error") or "approval violation")
        merged_metadata = dict(metadata or {})
        externally_blocked, external_reason = self._all_attempts_externally_blocked()
        if externally_blocked and status == "abstained":
            result = None
            merged_metadata["external"] = True
            merged_metadata["external_reason"] = external_reason or "external"
            merged_metadata["blocked_hosts"] = self._blocked_hosts_bounded()
        if self._approval_violation is not None:
            merged_metadata["approval_violation"] = dict(self._approval_violation)
        if self._budget_tracker is not None:
            merged_metadata["time_budget"] = self._budget_tracker.time_budget_metadata()
            merged_metadata["budgets"] = self._budget_tracker.action_budget_metadata()
        merged_metadata["plan_reuse"] = self._plan_reuse_status
        merged_metadata["plan_reuse_enabled"] = bool(self._plan_reuse_enabled)
        merged_metadata["plan_reuse_planner_calls_saved"] = int(self._plan_reuse_planner_calls_saved)
        merged_metadata["planner_calls_saved"] = int(self._plan_reuse_planner_calls_saved)
        if self._plan_reuse_fallback_reason:
            merged_metadata["plan_reuse_fallback_reason"] = self._plan_reuse_fallback_reason
        if self._plan_save_reason:
            merged_metadata["plan_save"] = self._plan_save_reason
        unclean_audits = [dict(a) for a in self._leaf_attempt_audits if not a.get("clean")]
        merged_metadata["planner_calls_physical"] = int(self._planner_attempts)
        merged_metadata["planner_attempts"] = int(self._planner_attempts)
        merged_metadata["leaf_audit"] = {
            "attempts": len(self._leaf_attempt_audits),
            "unclean_attempts": len(unclean_audits),
            "unclean": unclean_audits[-8:],
        }
        merged_metadata["diagnostics"] = {
            "finish_repairs_used": int(self._finish_repair_attempts),
            "readonly_retries_used": int(self._readonly_retries_used),
            "planner_retries_used": int(self._planner_retries_used),
            "planner_calls_physical": int(self._planner_attempts),
            "planner_attempts": int(self._planner_attempts),
            "blocked_hosts": self._blocked_hosts_bounded(),
            "classes": dict(sorted(self._diagnostic_counts.items())),
        }
        return CompassResult(
            status=status,
            result=result,
            reason=reason,
            receipts=list(self.receipts),
            traces=[t.to_dict() for t in self.traces],
            planner_calls=self.planner_calls,
            planner_usd=round(self.planner_usd, 6),
            planner_usd_held=round(self.planner_usd_held, 6),
            usd_unknown_calls=self.usd_unknown_calls,
            planner_latency_s=round(self.planner_latency_s, 3),
            leaf_llm_calls=self.leaf_llm_calls,
            leaf_usd=round(self.leaf_usd, 6),
            leaf_usd_held=round(self.leaf_usd_held, 6),
            latency_s=latency_s,
            compass_model=str(self.compass_model),
            leaf_model=str(self.leaf_model),
            leaf_provider=self.leaf_provider,
            leaf_billing_mode=self.leaf_billing_mode,
            provider_responses=list(self.provider_responses),
            errors=list(self.errors) + list(errors or []),
            metadata=merged_metadata,
            late_receipts=list(self.late_receipts),
            discarded_receipts=list(self.discarded_receipts),
        )

    # ------------------------------------------------------------------ sessions/ids

    def _session_id(self, label: str | None) -> str | None:
        if not label:
            return None
        if label in self._sessions:
            return self._sessions[label][1]
        for _known_label, (_handle, sid) in self._sessions.items():
            if label == sid:
                return sid
        handle = self.session_factory()
        if isinstance(handle, str):
            sid = handle
        else:
            sid = getattr(handle, "session_id", None)
        if not sid:
            raise ResolutionError("session factory did not return a session id")
        self._sessions[label] = (handle, str(sid))
        return str(sid)

    def _close_sessions(self) -> None:
        sessions = list(self._sessions.items())
        self._sessions.clear()
        self._close_session_list(sessions)

    def _close_session_list(self, sessions: list[tuple[str, tuple[Any, str]]]) -> None:
        for _label, (handle, sid) in sessions:
            try:
                if hasattr(handle, "close"):
                    handle.close()
                else:
                    self.close_session(sid)
            except Exception:
                pass

    def _fresh_action_id(self, prefix: str) -> str:
        self._action_serial += 1
        safe = re.sub(r"[^A-Za-z0-9_-]+", "-", prefix).strip("-") or "action"
        candidate = f"{safe}-{self._action_serial}"
        while candidate in self.values or candidate in self._used_action_ids:
            self._action_serial += 1
            candidate = f"{safe}-{self._action_serial}"
        return candidate


def triage(goal: str | GoalSpec, *, compass_model: Any = None, triager_model: Any = None,
           leaf_model: Any = "openai:gpt-6.1-sol@medium", commit_approved: bool = False,
           complete: Callable | None = None, solve_step: Callable | None = None,
           registry: SiteRegistry | None = None, max_turns: int | None = None, max_steps: int | None = None,
           no_progress_turns: int = 4, max_time_s: float = 600.0, hard_max_time_s: float = 1500.0,
           mapping_allowance_s: float = 300.0, progress_credit_s: float = 45.0,
           max_parallel: int = 3, metadata: dict | None = None,
           granted_hosts: list[str] | None = None, granted_auth_states: list[str] | None = None,
           plan_reuse: bool | None = None, approved_commit_count: int | None = None,
           max_finish_repairs: int | None = None) -> CompassResult:
    """Programmatic triage API.

    ``complete`` and ``solve_step`` are injectable for offline tests; production defaults are the provider
    registry and Atlas leaf solver. External commits are blocked unless ``commit_approved=True`` on this
    invocation/GoalSpec. Approval and evidence never carry over from a previous run.
    """
    if not isinstance(commit_approved, bool):
        raise TypeError("commit_approved must be a bool")
    if isinstance(goal, GoalSpec):
        spec = goal
        updates: dict[str, Any] = {}
        if commit_approved and not spec.commit_approved:
            updates["commit_approved"] = True
        if granted_hosts is not None:
            updates["granted_hosts"] = granted_hosts
        if granted_auth_states is not None:
            updates["granted_auth_states"] = granted_auth_states
        if plan_reuse is not None:
            updates["plan_reuse"] = bool(plan_reuse)
        if approved_commit_count is not None:
            updates["approved_commit_count"] = approved_commit_count
        if max_finish_repairs is not None:
            updates["max_finish_repairs"] = max_finish_repairs
        if max_turns is not None:
            updates["sanity_max_turns"] = max_turns
        if max_steps is not None:
            updates["sanity_max_actions"] = max_steps
        if updates:
            spec = dataclass_replace(spec, **updates)
    else:
        spec = GoalSpec(
            str(goal), commit_approved=commit_approved, no_progress_turns=no_progress_turns,
            max_time_s=max_time_s, hard_max_time_s=hard_max_time_s,
            mapping_allowance_s=mapping_allowance_s, progress_credit_s=progress_credit_s,
            metadata=dict(metadata or {}), granted_hosts=granted_hosts,
            granted_auth_states=list(granted_auth_states or []),
            sanity_max_turns=200 if max_turns is None else max_turns,
            sanity_max_actions=400 if max_steps is None else max_steps,
            plan_reuse=True if plan_reuse is None else bool(plan_reuse),
            approved_commit_count=1 if approved_commit_count is None else approved_commit_count,
            max_finish_repairs=2 if max_finish_repairs is None else max_finish_repairs,
        )
    engine = CompassEngine(compass_model=compass_model, triager_model=triager_model, leaf_model=leaf_model,
                           complete=complete, solve_step=solve_step, registry=registry,
                           commit_approved=spec.commit_approved, max_parallel=max_parallel)
    return engine.run(spec)


run = triage
TriagerEngine = CompassEngine
