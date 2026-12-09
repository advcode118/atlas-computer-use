"""Core Plan → Execute → Observe/Reason → Replan loop for the Atlas compass."""
from __future__ import annotations

import ast
import copy
import hashlib
import inspect
import json
import math
import os
import re
import threading
import time
from concurrent.futures import (FIRST_COMPLETED, Future, ThreadPoolExecutor, TimeoutError as FutureTimeoutError,
                                wait)
from dataclasses import replace as dataclass_replace
from decimal import Decimal, InvalidOperation
from typing import Any, Callable
from urllib.parse import parse_qsl, unquote, unquote_plus, urlparse

from .. import auth, llm, providers, runtime, scriptgen, store
from ..compass_defaults import DEFAULT_COMPASS_MODEL
from ..contract import ExecutionReceipt, StepSpec, output_contract_key, request_is_write_for_read_only
from .compute import (
    ComputeError,
    _check_ranked_outputs_are_sorted,
    OriginEvaluator as _OriginEvaluator,
    _derive,
    _dict_dispatch_parts,
    ProvenanceEvaluator as _ProvenanceEvaluator,
    _label_core_spans,
    _origin_shape_at,
    _origin_shape_from_value,
    _origin_shape_state,
    _same_value,
    _shape_at,
    _shape_grounded,
    _specific_label_matches,
    evaluate,
    parse_compute_expression,
)
from .models import (AUDIT_TRUNCATED_ERROR, TERMINAL_ACTIONS, GoalSpec, StepTrace, CompassAction, CompassResult,
                     receipt_public_dict, receipt_usd_held)
from . import actions_api, diagnostics, plan_cache
from .safety import (BudgetTracker, Budgets, commit_block_reason, default_start_url,
                     effective_effect_class, external_commit_intent, host_matches, normalize_host,
                     parse_authority, validate_start_url)
from .site_registry import SiteRegistry

from .safety import GrantedScope, check_scope, classify_effect


_SITE_REGISTRY_ENSURE_MAP = SiteRegistry.ensure_map
DEFAULT_MAX_PARALLEL = 6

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
   For extract_records, output_schema may use {"fields":["name","amount"],"field_types":{"name":"string","amount":"number"},"min_items":1,
   "strict_fields":true}; declare field_types for every numeric or boolean field. Omit max_items for exhaustive index/release tables so
   a complete 150-300 row extraction neither truncates nor fails a guessed cap. postcondition may use url_contains, url_regex, text_contains, not_text_contains, min_items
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
   values verbatim from task/start_url. create_action requires at least one declared parameter in params; for 0-param page reads, emit run_step
   instead of create_action rather than inventing a dummy parameter. It first ensures the map, then writes and verifies the action. Prefer medium-grain
   actions that return all needed records or all metadata fields for one page; never create micro-steps such as "click X"
   or "read one cell". Arithmetic, filtering, ranking and comparison belong in compute, never inside an action.
6. {"type":"compute","id":"calc-1","expression":"<safe expression>","inputs":{"name":"@step-1.output"},
   "depends_on":["step-1"]} — deterministic arithmetic/comparison/sorting over verified values. Supported functions:
   len, sum, min, max, sorted, round, abs, int (including int(s, base) such as int(s, 16)), float, str, bool, list,
   pluck, where, first, join, get, replace, lower, upper, strip, lstrip, rstrip, removeprefix, removesuffix,
   startswith, endswith, split, any, all, zip, enumerate, date_iso,
   date_diff_days(later, earlier) and days_between(later, earlier) return (later - earlier).days (use abs(...) for unsigned gaps),
   parse_date, fromisoformat, strptime, re_extract, ascii_hex, num, map, filter, sum_by, count_by, dict_by.
   re_extract(text, pattern, group=0) takes text FIRST, pattern SECOND; never write re_extract(pattern, text).
   join(items, sep) joins a list of strings with sep.
   For per-row work use the lazy bounded forms map(rows, 'x', template), filter(rows, 'x', predicate),
   sum_by(rows, 'x', numeric_template), count_by(rows, 'x', string_key_template), and
   dict_by(rows, 'x', string_key_template, value_template); the element count comes
   from the runtime sequence (maximum 5000). The accepted single-generator comprehensions are:
   [template for x in rows] or [template for x in rows if predicate] mean the corresponding map/filter form,
   and {key: value for x in rows} means dict_by. Use num(x['field']) explicitly before summing numeric-looking text
   such as '1,836' — sum never coerces strings, and unit/prose text such as '$2.5 billion' is not numeric.
   For sorted/min/max/sum, key may be a field-path string; pluck(rows, "field") extracts a field list,
   where(rows, "field", "<", value) filters, and get(row, "field", None) reads an optional field cleanly. get also accepts
   an integer list index, replace accepts an optional count, and strip/lstrip/rstrip accept optional chars.
   extract_records output is a top-level list: reference it as @step.output, then index or aggregate its records in compute.
   To rank/order grounded items, use pluck(sorted([{"v": a_name, "k": a_val}, ...], key="k", reverse=True), "v").
   In that form, each "v" MUST reference a grounded field from each receipt/record (for example a["name"] or a["title"]), never a bare string literal answer.
   For derived strings or notes (e.g. composite labels or evidence_note), build them in compute with an f-string citing grounded values (e.g. f"{a}_to_{b}" or f"Absent; listing starts with {first}") so provenance stays grounded.
7. {"type":"finish","id":"finish","result":<final JSON result>,"sources":["step-1","calc-1"]} — only when every web
   fact in result is grounded in successful verified receipts or computes derived from them.
8. {"type":"abstain","id":"abstain","result":null,"reason":"<why>"} — when evidence is missing, blocked,
   external, or not found. result must be null unless every field is grounded in verified @step.output references
   (or verified target-specific absence evidence named in sources). Never invent a value.
9. {"type":"request_approval","id":"approval","reason":"<what needs approval>"} — for an external commit when the
   caller has not explicitly approved commits.

References and dependencies:
- "depends_on" names action ids that must complete successfully first. References imply dependencies even when depends_on is omitted. Action ids must be unique across the whole run.
- Exact strings like "@step-1" or "@step-1.output" in inputs/result/task/start_url are replaced with that action's
  verified output. Nested paths such as "@step-1.output.items.0.price" are supported.
- "{{step-1.output}}" may be embedded inside a longer task string.
- A reference may only point to a successful earlier action. If it cannot resolve, the action will not execute.

Planning rules:
- Turn 1 context may include preloaded_site_capabilities/site_inventory for goal hosts, read synchronously from Atlas's local store with no network I/O. When a host is covered there, do not emit a redundant inspect_site for it; dispatch independent call_action/create_action/run_step work directly.
- Prefer callable verified actions shown by inspect_site or the preloaded capabilities. Use call_action when one fits, create_action when no action fits but the capability is reusable, and run_step only for one-off leaf work. For an unmapped read-only host where start_url is already known, emit run_step directly in Turn 1 (Atlas auto-bootstraps the map in <0.5s) instead of spending a separate ensure_map turn first.
- Batch work aggressively: emit every independent leaf step in the same turn. Use dependencies only when a later
  action genuinely needs an earlier output or browser state. Do not spend extra turns on independent reads.
- One-shot batching for speed: when the goal's URL(s) and required fields are known up front, declare explicit
  `output_schema` field names on your `run_step` / `create_action` step(s) AND emit the dependent `compute`
  (`depends_on`) AND `finish` (`depends_on`) in the SAME Turn 1 batch. If a leaf returns unexpected field names
  or `compute` errors, you will automatically get a follow-up turn to inspect the receipt and repair.
- In `where(rows, field, op, val)`, supported operators are `==`, `!=`, `<`, `<=`, `>`, `>=`, `startswith`,
  `endswith`, `contains`, `in`, `not_in`, and `regex`.
- Check "already_verified_facts" before planning a leaf. Never ask again for data already verified there.
- "reusable_verified_leaf_specs" lists leaf steps verified on earlier attempts of this exact goal. When you
  need the same page data, re-emit that run_step with the identical task text, site, start_url and
  output_schema: the exact script cache then re-runs it against the live page with zero leaf model calls
  while re-verifying everything. Never rephrase a leaf you can reuse verbatim; rephrase only when you need
  different data.
- "required_output_coverage" is the closure table for the goal's requested output keys. Once every required key
  is covered by a verified fact or grounded compute, compute any remaining derived values and emit finish in that
  same turn. Never re-extract a field that is already verified; use the receipt already in context.
- A leaf/action should extract raw page data at medium grain: all needed records on a list page, or all needed metadata fields for one detail page. Do arithmetic, filtering, comparisons and ranking in a compute action, never inside an action.
- When the goal names a category/member type (for example runways), either extract only rows explicitly belonging to that category or mark the leaf as a raw superset for later compute filtering and include each row's explicit category/type identity. Always use compute membership filtering before counting, summing, comparing, or finishing such rows.
- Once compute over verified receipts is enough to answer, emit finish immediately in that same planning turn.
- In compute expressions, do NOT use Python slicing (`rows[1:]`), loops, assignments, lambdas, nested comprehensions, or multiple-generator comprehensions. Single-generator comprehensions are allowed in the forms `[template for x in rows]`, `[template for x in rows if predicate]`, and `{key: value for x in rows}`; they compile to the same provenance-preserving lazy forms as `map(rows, 'x', template)` / `filter(rows, 'x', predicate)` / `dict_by`. Also use `where(rows, field, op, val)`, `pluck(rows, field)`, `len(...)`, `sum(...)`, `first(...)`, `sorted(...)`, `sum_by`, and `count_by` where they are clearer. Never unroll hundreds of rows with indexed template duplication.
- To name a winner or group label, prefer selecting a field of the winning verified record (for example,
  rowA["title"] if a > b else rowB["title"]); that form stays grounded through receipt origins. Quoted labels
  that appear verbatim in the goal are a fallback for a two-way comparison, never a substitute for evidence.
- Normalize decorated dates with date_iso(...), and strip trailing signature/prose decorations in compute with
  re_extract(...) or split(...) so every returned field is a clean atomic value. Use compute (IfExp, re_extract,
  ascii_hex, date_iso) for every derived branch/winner/label field, then reference @calc.output in finish.result.
- For comparative, date-gap, arithmetic, or multi-field answers, extract the underlying facts first, then use one
  compute action (e.g. date_iso/date_diff_days) to calculate the derived value, and ALWAYS return a structured JSON object in finish containing BOTH
  the extracted source values (e.g. both underlying release dates or counts) AND the computed result (e.g. days_between or diff)
  — never return only a bare scalar without the underlying verified source values. Finish by referencing @step/@calc
  outputs, never by retyping any of those values as literals.
- When a field is present only on some records, do not make it a required typed field on every record; extract the always-present fields and ask for the sparse marker as a separate list (an empty list [] is valid when a record legitimately has zero items, such as obsoletes or updates) or an optional string field.
- For an absent item on a reachable HTTP-200 index/listing, prefer one extract_records step for the complete raw
  rows followed by compute membership/filtering (for example len(where(rows, "version", "==", target)) > 0).
  Do not ask the leaf to guess existence in the target's wording, and do not include the target in the raw-row
  extraction task unless it is needed to navigate. An empty filtered result over verified rows is evidence of
  absence; finish or abstain from that evidence rather than rephrasing the same lookup.
  When a goal asks for a JSON object reporting presence/absence (e.g. `found: false` with `null` fields when an
  item is missing from a reachable HTTP-200 listing), extract the complete rows with `extract_records`, compute
  `found = len(where(rows, ...)) > 0` and the full JSON dict (with `None` for missing fields) inside `compute`,
  and emit `finish` (NOT `abstain`).
- When the goal says to open specific pages ("open /docs/html/ and /docs/html/apa.html"), every named page must be the
  start_url of its own leaf, even an index/hub page (extract its table of contents or links); never skip a named page.
- On cross-site tasks where a secondary host is linked from the initial page rather than spelled out in the goal,
  first extract the links from the first page and use those verified URLs/hosts, never guessing URLs on an unlisted host.
- After a leaf abstains or fails, never repeat the same request. Any retry on the same page must materially change
  the request, for example fewer fields or raw records instead of an aggregate; otherwise choose another evidence
  path. A verified not-found/empty extraction is terminal evidence for that target on that page, not a prompt to retry.
  An abstained or unverified leaf is not proof of absence.
- Do not emit more actions than needed. Replan after observing receipts only when the next action depends on what was found.
- After a failed mutating step, never repeat it unchanged. Use the automatic/read-only observation in the transcript and
  decide whether a different, justified step is appropriate.
- If a receipt is failed, abstained, external, blocked, or unverified, either choose a genuinely different evidence path
  or abstain. Do not fill gaps from memory.
- When the goal asks for a comparison, difference, growth, or change without mandating a rigid key schema, include a
  concise grounded "summary" string computed in the compute action (for example with an f-string over verified values),
  alongside the underlying grounded fields.
- For file sizes, extract displayed size text verbatim (e.g. `'2.3 MiB'`, `'4.1M'`); never ask a leaf to convert human-readable units into exact byte counts, and compare sizes in compute with `size_bytes(s)` (never string-sort sizes or write manual unit multipliers).
- Always normalize displayed dates with `date_iso(...)` BEFORE `min`/`max`/`sorted` date comparisons (never compare raw date strings like `'2022-Mar-01'` vs `'2022-Jul-01'`).
- On retry, always keep the exact `start_url` from the goal (never substitute a redirect destination URL).
- Whenever a leaf extracts a list of items into an object field (e.g. `new_libraries`), declare `"type": "array"` / `field_types: {"<field>": "list"}` so even a 1-item list is returned as a JSON array.
- Keep Turn-1 output compact for speed: leave `thought` empty `""`, omit default fields (`effect_class`, `postcondition`), write crisp one-sentence leaf `task` descriptions, combine all derived fields into ONE `compute` action returning the exact final JSON object, and set `finish.result` to `"@calc.output"` directly instead of repeating every key (never put ungrounded literal constants in `finish.result`).
- Final results should be compact JSON using exactly the keys requested by the goal. Include no unsupported extra keys.
  CRITICAL: EVERY value inside finish.result MUST be an "@..." reference string (for example "@step-1.output",
  "@step-1.output.release_date", or "@calc-1.output") pointing to a verified leaf or compute action — NEVER copy a
  string, date, or number literal into finish.result (retyping a literal causes finish to be refused).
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
_ABSENCE_NOTE_KEYS = frozenset({"evidence_note", "absence_note", "note", "reason", "explanation", "summary"})
_ABSENCE_NOTE_MAX_CHARS = 300
_ABSENCE_NOTE_NUMBER_RE = re.compile(r"\d+(?:\.\d+)*")
_ABSENCE_NOTE_PHRASE_RE = re.compile(
    r"(?i)\b(?:absent|not\s+found|missing|no\s+(?:match(?:es|ing)?|entr(?:y|ies)|results?|records?|rows?|items?|files?)|"
    r"does\s+not\s+exist|not\s+present|not\s+listed|unavailable|none\s+found|0\s+results?|zero\s+results?)\b"
)
_ABSENCE_NOTE_NEGATED_ABSENCE_RE = re.compile(
    r"(?i)\b(?:not|never|no\s+longer|isn't|isnt|wasn't|wasnt|aren't|arent)\s+(?:absent|missing|unavailable)\b"
)
_ABSENCE_NOTE_GRAMMAR_RE = re.compile(
    r"(?i)^"
    r"(?:(?:checked|inspected|searched)\s+\d+\s+(?:rows?|entries|files?|items?|records?|results?)\s*[;:,]\s*)?"
    r"(?:"
    r"(?:(?:the\s+)?(?:archive\s+target|target|file|entry|item|record|result|package|release|[A-Za-z0-9_./-]{2,64})\s+"
    r"(?:(?:is|was)\s+)?(?:absent|not\s+found|not\s+present|not\s+listed|missing|does\s+not\s+exist|unavailable))"
    r"|(?:no\s+(?:matching\s+)?(?:entries|matches|results|records|rows|items|files)(?:\s+(?:found|present|listed))?)"
    r"|(?:(?:0|zero|none)\s+(?:matching\s+)?(?:results?|entries|matches|records?|rows?|items?|files?)(?:\s+found)?)"
    r"|(?:absent|not\s+found|missing|unavailable|none\s+found)"
    r")"
    r"(?:\s+(?:in|on)\s+(?:the\s+)?(?:directory|listing|index|page|archive|[A-Za-z0-9_./-]{2,64}))?"
    r"\.?$"
)
_ABSENCE_NOTE_GOAL_QUOTED_RE = re.compile(r"['\"]([^'\"]{3,120})['\"]")
_USER_ACTION_EXTERNAL_RE = re.compile(
    r"(?i)(?<!\w)(?:captcha|turnstile|verify\s+(?:that\s+)?you\s+(?:are\s+)?human|verify\s+you\s+are\s+human|"
    r"human\s+verification|bot[-_ ]challenge|cloudflare\s+(?:turnstile|challenge)|are\s+you\s+a\s+robot|robot\s+challenge|"
    r"needs_sign_in|sign[-_ ]?in(?:\s+required)?|login\s+required|authentication\s+required|auth\s+required)(?!\w)"
)
_CLAUDE_LEAF_IDS = {"claude-opus-5-5": "claude-opus", "claude-sonnet-5-5": "claude-sonnet"}
LEAF_ACTION_TYPES = frozenset({"run_step", "call_action", "create_action"})
REPLAYABLE_ACTION_TYPES = frozenset({"inspect_site", "ensure_map", "run_step", "call_action", "compute"})
_COMPUTE_INPUT_FUNCTIONS = {
    "len", "sum", "min", "max", "sorted", "round", "abs", "int", "float", "str", "bool", "list",
    "pluck", "where", "first", "join", "get", "replace", "lower", "upper", "strip", "lstrip", "rstrip",
    "removeprefix", "removesuffix", "startswith", "endswith", "split", "any", "all",
    "zip", "enumerate", "date_iso", "date_diff_days", "parse_date", "fromisoformat", "strptime", "days_between",
    "re_extract", "ascii_hex", "size_bytes", "num", "map", "filter", "sum_by", "count_by", "dict_by",
}

_COMPACT_PLANNER_ADDENDUM = """

COMPACT PLANNER MODE (required when this section is present):
- Omit JSON fields when they are defaults: task_kind="extract_value", effect_class="read_only", stale=false,
  allow_mutation_retry=false, and empty inputs/depends_on/params objects. Never omit a finish/abstain "sources" list:
  list every leaf and compute id the answer comes from. Omit depends_on entries already
  implied by @id references. Omit redundant site when it is exactly derivable from start_url. Keep
  id/type/task/start_url and any non-default grounding fields.
- In compute expressions prefer sugar: row(rows, field, value) instead of first(where(rows, field, '==', value));
  rows_by for where(...,'==',...); has(rows, field, value) for existence; iso/days/sz/rmpre/rmsuf/strp/rex/pdate
  for date_iso/date_diff_days/size_bytes/removeprefix/removesuffix/strptime/re_extract/parse_date.
- Inside one dict-valued compute expression, later values may use v(0),
  v(1), ... for earlier positional values, or unambiguous named intermediates through lets. Use this instead of repeating the same extraction. For repeated rows[i]
  templates prefer the lazy runtime-sized forms map(rows, 'x', template), filter(rows, 'x', predicate),
  sum_by(rows, 'x', numeric_template), count_by(rows, 'x', string_key_template), and
  dict_by(rows, 'x', string_key_template, value_template). Single-generator comprehensions
  [template for x in rows], [template for x in rows if predicate], and {key: value for x in rows} compile to those forms. Literal-count
  imap(rows, count, 'x', template) remains available for small fixed runs; imap(rows, len(rows), 'x', template)
  is accepted and routes to lazy map. Concatenate adjacent fixed indexed runs with
  imapcat(imap(...), imap(...)). Use isop(x, fmt) for date_iso(strptime(x, fmt)), isod(x) for
  date_iso(first(split(x, ' '))), fb(x) for {'filename': x['filename'], 'bytes': size_bytes(x['size'])},
  fds(x) for {'filename': x['filename'], 'date': date_iso(x['date']), 'size': size_bytes(x['size'])}, and
  ld(label, days) for {'label': label, 'days': days}. For expensive reused row extractions use lets({'name': expr}, body).
  These forms are expanded before validation/evaluation, so use them exactly as documented and do not invent others.
"""


_ABSTAIN_AUDIT_MAX_TIME_S = 90.0
_ABSTAIN_AUDIT_MAX_ACTIONS = 8
_ABSTAIN_AUDIT_MAX_FOLLOWUP_TURNS = 1

_ABSTAIN_AUDIT_SYSTEM = """You are the ABSTAIN AUDITOR for Atlas Compass.
You see a goal, the verified receipts, the failed actions with their errors, and the exact reason Compass is about to abstain.
Decide only whether the abstention is necessary. You do not browse directly, you never use parametric memory for web facts,
and you must never output or invent an answer value.

Return exactly one JSON object, no prose:
1. {"decision":"CERTIFY_ABSTAIN","reason":"<why no materially different verified path exists>"}
2. {"decision":"TRY_ALTERNATIVE","reason":"<why this is materially different>","actions":[<one normal Compass action batch>]}

Choose TRY_ALTERNATIVE only for a concrete, materially different evidence path or a compute/finish rewrite:
another page on the same required site, a visible download/CSV/API/sub-page, a smaller/raw extraction that avoids the prior
schema failure, or a compute expression over already verified receipts that avoids the refused construct. Do not rephrase
the same failed lookup. If the failure is only compute/finish wiring over verified receipts, prefer a compute rewrite with
no new leaf. If every required page is blocked by an access-control challenge and the evidence contains no allowed alternate
same-site path, certify the abstain.

Action objects use the normal Compass schema. Use fresh ids prefixed "audit-". Leaf actions are run_step/call_action/create_action;
compute actions use {"type":"compute","id":"audit-calc","expression":"<safe expression>","inputs":{"name":"@step.output"},"depends_on":["step"]};
finish uses {"type":"finish","id":"audit-finish","result":...,"sources":[...],"depends_on":[...]}. Do not emit abstain or
request_approval. Every value inside finish.result must be an "@..." reference to verified leaf output or grounded compute output.
The normal verifier will reject literals, references to failed receipts, ungrounded compute, and any fabricated value.
"""


def _planner_system_prompt() -> str:
    if os.environ.get("ATLAS_COMPACT_PLANNER") == "1":
        return PLANNER_SYSTEM + _COMPACT_PLANNER_ADDENDUM
    return PLANNER_SYSTEM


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
    if spec.provider == "anthropic" and spec.model in providers.ANTHROPIC_API_MODELS:
        return spec, f"anthropic:{spec.model}", "anthropic", "api"
    if spec.provider == "claude" and spec.model in _CLAUDE_LEAF_IDS:
        leaf_id = _CLAUDE_LEAF_IDS[spec.model]
        if leaf_id in llm.CLAUDE_MODELS:
            return spec, leaf_id, "claude", "subscription"
    raise ValueError(
        f"{spec.provider}:{spec.model} is not executable as an Atlas leaf; use a priced OpenAI/Anthropic model "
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


def _parallel_start_url_key(value: Any) -> str:
    """Canonical URL identity used only to avoid concurrent duplicate read targets."""
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        return plan_cache.canonical_record_identity_url(text)
    except (TypeError, ValueError):
        return text


def _parallel_read_target_key(spec: StepSpec) -> tuple[str, str, str]:
    """Conservative identity for work that must not run beside itself.

    Distinct read-only extractions may share one URL (for example one leaf reads a catalog
    table while another reads the summary table on the same page). Those are independent
    browser reads and can overlap. Only the same normalized request on that same URL is
    treated as a duplicate target and kept sequential.
    """
    host_key = normalize_host(spec.site or spec.start_url) or spec.site or ""
    url_key = _parallel_start_url_key(spec.start_url)
    request_key = _canonical_json({
        "task": " ".join(str(spec.task or "").split()).casefold(),
        "task_kind": spec.task_kind,
        "output_schema": spec.output_schema or {},
        "postcondition": spec.postcondition or {},
        "forced_params": spec.forced_params or {},
        "answer_format": spec.answer_format or "",
    })
    return host_key, url_key, request_key


def _created_action_call_params(created_sig: dict[str, Any], declared_params: dict[str, Any]) -> dict[str, Any]:
    """Drop creation-time values that script generation demoted out of the callable signature."""
    signature_params = created_sig.get("params") if isinstance(created_sig.get("params"), dict) else {}
    aliases = created_sig.get("param_aliases") if isinstance(created_sig.get("param_aliases"), dict) else {}
    accepted = {str(name) for name in signature_params}
    canonical_declared: set[str] = set()
    for name, detail in signature_params.items():
        canonical = detail.get("canonical_param") if isinstance(detail, dict) else None
        canonical_declared.add(str(canonical or aliases.get(name) or name))
    for planner_name, canonical in aliases.items():
        if str(canonical) in canonical_declared:
            accepted.add(str(planner_name))
    return {
        str(name): copy.deepcopy(value)
        for name, value in (declared_params or {}).items()
        if str(name) in accepted
    }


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
    # Positional table structure names no subject (row.cells[0] is a column of the row, not another entity).
    "cell", "cells", "column", "columns", "cols", "field", "fields", "entry", "entries", "table", "tables",
}
# Generic attribute/unit words never identify an entity: "runway_subsection_types" is still about runways.
# Entity words (codes, names, versions) are deliberately absent, so "runway_lengths_lax" stays a mismatch.
_SUBJECT_ATTRIBUTE_WORDS = {
    "type", "types", "kind", "kinds", "length", "lengths", "width", "widths", "size", "sizes", "date", "dates",
    "name", "names", "label", "labels", "title", "titles", "text", "texts", "count", "counts", "number", "numbers",
    "total", "totals", "list", "lists", "id", "ids", "code", "codes", "status", "year", "years", "heading",
    "headings", "detail", "details", "fact", "facts", "info", "subsection", "subsections", "section", "sections",
    "feet", "ft", "meters", "metres", "m", "km", "miles", "mi", "kg", "lbs", "usd", "percent", "pct",
}


def _subject_key_tokens(value: Any) -> list[str]:
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(value or ""))
    return re.findall(r"[a-z0-9]+", text.casefold())


def _subject_key_in_text(key: str, text: str) -> bool:
    """Whether a structured subject key is named as a phrase in the goal text."""
    parts = _subject_key_tokens(key)
    if not parts:
        return False
    haystack = "-".join(re.findall(r"[a-z0-9]+", (text or "").casefold()))
    last = parts[-1]
    variants = {last}
    if len(last) > 3 and last.endswith("s") and not last.endswith("ss"):
        variants.add(last[:-1])  # 'display_events' container for a goal naming 'display_event_count'
    elif len(last) > 2 and last.isalpha():
        variants.add(last + "s")
    for variant in variants:
        needle = "-".join(parts[:-1] + [variant])
        if needle and re.search(r"(?<![a-z0-9])" + re.escape(needle) + r"(?![a-z0-9])", haystack):
            return True
    return False


_VERSION_SERIES_LABEL_RE = re.compile(
    r"v?(\d+(?:\.\d+)+)(?:\.x|\.\*)?(?:[_\- ](?:series|branch|line|releases?|stream))?", re.I)
_VERSION_TOKEN_RE = re.compile(r"(?<![\d.])v?(\d+(?:\.\d+)+)(?![\d.]*\d)")


def _version_series_core(label: str) -> str | None:
    """``3.5`` for series labels such as ``3.5_series``, ``3.5.x`` or ``v3.5 branch``; else None."""
    match = _VERSION_SERIES_LABEL_RE.fullmatch((label or "").strip())
    return match.group(1) if match else None


def _version_in_series(identity: str, series: str) -> bool:
    """Whether a row identity names exactly one version, and it lies in ``series`` (3.5 or 3.5.<n>...)."""
    versions = {m.group(1) for m in _VERSION_TOKEN_RE.finditer(str(identity or ""))}
    if len(versions) != 1:
        return False
    version = next(iter(versions))
    return version == series or version.startswith(series + ".")


def _label_word_set(text: str) -> set[str]:
    """Alphabetic words of 3+ letters, casefolded, with a plural ``s`` dropped (``rows`` ~ ``row``)."""
    words = set()
    for word in re.findall(r"[a-z]+", (text or "").casefold()):
        if len(word) < 3:
            continue
        words.add(word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word)
    return words


def _distinctive_label_words_bind(label: str, contestants: set[str], own_context: set[str],
                                  peer_contexts: list[set[str]]) -> bool:
    """Bind a summary label (``vlc_2x_branch_rows``) to its own leaf by words no peer leaf shares.

    The label needs a word found in its own leaf's task/URL and in no peer leaf's, and its leaf may not
    mention any word that only another contestant label has, so swapped labels fail both ways.
    """
    if not peer_contexts:
        return False
    label_words = _label_word_set(label)
    distinctive = {w for w in label_words if w in own_context and not any(w in peer for peer in peer_contexts)}
    if not distinctive:
        return False
    for other in contestants:
        if other == label:
            continue
        if (_label_word_set(other) - label_words) & own_context:
            return False
    return True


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


_TARGET_WORD = r"[A-Za-z][\w+.#-]*"
_TARGET_ENTITY_PATTERN = (
    r"(?!(?:major|minor|patch)\b)" + _TARGET_WORD +
    r"(?:\s+(?!(?:major|minor|patch)\b)" + _TARGET_WORD + r"){0,4}?"
)
_TARGET_VERSION_PATTERN = r"v?\d+(?:\.\d+)*(?:[-+][\w.-]*)?"
_TARGET_VERSIONED_RE = re.compile(
    r"\b(?P<entity>" + _TARGET_ENTITY_PATTERN + r")\s+"
    r"(?:(?P<qualifier>major|minor|patch)\s+)?(?:version|release)\s+"
    r"(?P<version>" + _TARGET_VERSION_PATTERN + r")\b",
    re.I,
)
# Adjacent entity/version forms ("curl 99.0.0", "PostgreSQL 99") are the same target.  The
# inverse is deliberately not true: a bare number is never an identity by itself.
_TARGET_BARE_VERSION_RE = re.compile(
    r"\b(?P<entity>" + _TARGET_ENTITY_PATTERN + r")\s+"
    r"(?P<version>" + _TARGET_VERSION_PATTERN + r")\b",
    re.I,
)
_TARGET_LEADING_STOPWORDS = {
    "a", "an", "and", "are", "as", "ascertain", "at", "be", "by", "calculate", "check", "checking", "compare", "confirm", "do", "does",
    "again", "date", "dates", "determine", "evaluate", "fetch", "find", "for", "from", "get", "give", "identify", "if", "in", "inspect", "investigate", "is", "it", "listed", "look", "lookup", "neither", "of", "on",
    "open", "or", "please", "provide", "release", "releases", "report", "return", "search", "see", "show", "state", "tell", "the", "their", "then", "to", "up", "verify",
    "version", "versions", "what", "when", "whether", "which", "with",
}
_TARGET_TRAILING_STOPWORDS = {"major", "minor", "patch", "release", "releases", "version", "versions"}


def _normalized_alnum_phrase(value: Any) -> str:
    return "-".join(re.findall(r"[a-z0-9]+", str(value or "").casefold()))


def _normalized_target_version(value: Any) -> str:
    text = str(value or "").strip().casefold()
    if text.startswith("v") and len(text) > 1 and text[1].isdigit():
        text = text[1:]
    if not re.fullmatch(_TARGET_VERSION_PATTERN, text, re.I):
        return ""
    return text


def _target_version_value_matches(target: dict[str, Any], value: Any) -> bool:
    """Whether evidence text names the target version, with major qualifiers admitting their minor lines."""
    version_key = str(target.get("version_key") or "")
    if not version_key:
        return False
    normalized = _normalized_target_version(value)
    if normalized == version_key:
        return True
    return bool(
        str(target.get("qualifier") or "").casefold() == "major"
        and re.fullmatch(r"\d+", version_key)
        and re.match(re.escape(version_key) + r"[.+-]", normalized)
    )


def _target_version_in_text(target: dict[str, Any], text: Any) -> bool:
    """Whether a version token inside free text is exactly/compatibly the target version."""
    if not isinstance(text, str) or not text:
        return False
    return any(
        _target_version_value_matches(target, match.group(0))
        for match in re.finditer(r"(?<![\w])" + _TARGET_VERSION_PATTERN + r"(?![\w])", text, re.I)
    )


def _clean_target_entity(value: str, *, allow_single_stopword: bool = False) -> str:
    words = [word.strip() for word in str(value or "").strip().split() if word.strip()]
    preserve_single = allow_single_stopword and len(words) == 1
    # Regex extraction starts at the earliest compatible word, so a nearby bare domain can be
    # captured as context before the real entity. Domains are locations, never entity names.
    words = [
        word for word in words
        if not (
            word.strip(".;:,()[]").islower()
            and re.fullmatch(r"(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)+", word.strip(".;:,()[]"))
        )
    ]
    while not preserve_single and words and words[0].casefold() in _TARGET_LEADING_STOPWORDS:
        words.pop(0)
    while words and words[-1].casefold() in _TARGET_TRAILING_STOPWORDS:
        words.pop()
    # The capture is bounded so nearby request wording cannot become part of a long purported
    # entity.  When it did capture context anyway, the immediately adjacent trailing words are the
    # most plausible entity phrase.
    if len(words) > 4:
        words = words[-4:]
    entity = " ".join(words).strip()
    if not entity or (not preserve_single and entity.casefold() in _TARGET_LEADING_STOPWORDS) or entity.casefold() in _TARGET_TRAILING_STOPWORDS:
        return ""
    # A multi-word proper entity normally carries capitalization somewhere.  Rejecting an
    # all-lowercase run such as "bare shared" keeps a shared number from inventing an identity,
    # while one-word lowercase project names ("curl", "django") remain valid.
    if len(words) > 1 and all(word.islower() for word in words):
        return ""
    return entity


def _target_spec(entity: str, version: str | None = None, *, span: tuple[int, int] | None = None,
                 qualifier: str | None = None, allow_single_stopword: bool = False) -> dict[str, Any] | None:
    entity = _clean_target_entity(entity, allow_single_stopword=allow_single_stopword)
    if not entity:
        return None
    entity_key = _normalized_alnum_phrase(entity)
    if not entity_key or re.fullmatch(r"v?(?:\d+(?:-\d+)*)", entity_key):
        return None
    version_key = _normalized_target_version(version) if version is not None else ""
    key = entity_key + ("-" + version_key if version_key else "")
    label = entity + ((" " + str(version).strip()) if version is not None and str(version).strip() else "")
    return {
        "key": key,
        "label": label,
        "entity": entity,
        "entity_key": entity_key,
        "version": str(version).strip() if version is not None else None,
        "version_key": version_key or None,
        "qualifier": str(qualifier).casefold() if qualifier else None,
        "span": span,
        "hosts": set(),
    }


def _extract_versioned_target_specs(text: str) -> list[dict[str, Any]]:
    """Entity-plus-version targets, never the version number or ``major`` alone."""
    found: dict[str, dict[str, Any]] = {}
    # URLs are locations, not entity wording. Blank them without moving offsets so neither their
    # host labels nor path words can be captured, while target spans still align with the goal text.
    search_text = _GOAL_URL_RE.sub(lambda match: " " * len(match.group(0)), text or "")
    matches = list(_TARGET_VERSIONED_RE.finditer(search_text)) + list(_TARGET_BARE_VERSION_RE.finditer(search_text))
    for match in sorted(matches, key=lambda m: (m.start(), 0 if "qualifier" in m.re.groupindex else 1)):
        spec = _target_spec(match.group("entity"), match.group("version"), span=match.span(),
                            qualifier=match.groupdict().get("qualifier"))
        if spec is not None:
            raw_entity = match.group("entity") or ""
            entity_offset = raw_entity.casefold().rfind(str(spec["entity"]).casefold())
            if entity_offset >= 0:
                spec["span"] = (match.start("entity") + entity_offset, match.end())
            found.setdefault(spec["key"], spec)
    return list(found.values())


def _expression_input_names(expression: str) -> set[str]:
    """Names used as data inputs in a compute expression, excluding direct allowlisted function calls."""

    class Visitor(ast.NodeVisitor):
        def __init__(self, bound: frozenset[str] = frozenset()) -> None:
            self.names: set[str] = set()
            self.bound = bound

        def visit_Name(self, node: ast.Name) -> None:  # noqa: N802 - ast visitor API
            if node.id not in self.bound:
                self.names.add(node.id)

        def visit_Call(self, node: ast.Call) -> None:  # noqa: N802 - ast visitor API
            # A direct function position is allowlisted syntax, but a method receiver is data.
            if isinstance(node.func, ast.Attribute):
                self.visit(node.func.value)
            if (isinstance(node.func, ast.Name) and node.func.id in {"map", "filter", "sum_by", "count_by", "dict_by"}
                    and len(node.args) == (4 if node.func.id == "dict_by" else 3)
                    and isinstance(node.args[1], ast.Constant)
                    and isinstance(node.args[1].value, str)):
                self.visit(node.args[0])
                child = Visitor(self.bound | {node.args[1].value})
                for template in node.args[2:]:
                    child.visit(template)
                self.names.update(child.names)
                return
            for arg in node.args:
                self.visit(arg)
            for keyword in node.keywords:
                self.visit(keyword.value)

    try:
        tree = parse_compute_expression(expression or "")
    except (SyntaxError, ComputeError):
        return set()
    visitor = Visitor()
    visitor.visit(tree)
    return visitor.names


def _exact_target_version_value_matches(target: dict[str, Any], value: Any) -> bool:
    """Whether a scalar is exactly the requested version token, with no major-line prefix widening."""
    version_key = str(target.get("version_key") or "")
    return bool(version_key) and _normalized_target_version(value) == version_key


def _exact_target_version_in_text(target: dict[str, Any], text: Any) -> bool:
    if not isinstance(text, str) or not text:
        return False
    return any(
        _exact_target_version_value_matches(target, match.group(0))
        for match in re.finditer(r"(?<![\w])" + _TARGET_VERSION_PATTERN + r"(?![\w])", text, re.I)
    )


def _ast_pattern_names(node: ast.AST) -> set[str]:
    if isinstance(node, ast.Name):
        return {node.id}
    if isinstance(node, ast.Starred):
        return _ast_pattern_names(node.value)
    if isinstance(node, (ast.Tuple, ast.List)):
        return {name for child in node.elts for name in _ast_pattern_names(child)}
    return set()


_TARGET_IDENTITY_FIELD_WORDS = frozenset({
    "basename", "code", "ean", "file", "filename", "fname", "href", "id", "isbn", "item", "key", "label", "link",
    "name", "number", "package",
    "pkg", "product", "release", "revision", "serial", "sku", "slug", "status", "tag",
    "title", "upc", "uuid", "version",
})
_TARGET_NONIDENTITY_FIELD_WORDS = frozenset({
    "amount", "author", "body", "comment", "content", "count", "created", "date", "day",
    "description", "license", "month", "position", "price", "quantity", "rank", "rating",
    "size", "summary", "text", "time", "timestamp", "total", "updated", "url", "year",
})


def _field_path_tokens(value: Any) -> list[str]:
    return [part for part in re.split(r"[^a-z0-9]+", str(value or "").casefold()) if part]


def _target_identity_field_plausible(field: Any, target: dict[str, Any]) -> bool:
    """Whether a row field can plausibly carry the target identity being filtered."""
    tokens = _field_path_tokens(field)
    if not tokens:
        return False
    if any(token in _TARGET_NONIDENTITY_FIELD_WORDS for token in tokens):
        return False
    if tokens[-1] in _TARGET_IDENTITY_FIELD_WORDS:
        return True
    explicit = target.get("identity_fields") or target.get("target_attributes") or ()
    if isinstance(explicit, str):
        explicit = (explicit,)
    normalized = _normalized_field_key(field)
    for attribute in explicit:
        attribute_tokens = _field_path_tokens(attribute)
        if attribute_tokens and (tokens[-1] == attribute_tokens[-1] or normalized == _normalized_field_key(attribute)):
            return True
    return False


def _ast_string_constant(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _ast_row_field_accesses(node: ast.AST, row_names: set[str]) -> list[str]:
    """Direct row-field paths accessed in a comprehension predicate."""
    parents = {child: parent for parent in ast.walk(node) for child in ast.iter_child_nodes(parent)}
    fields: list[str] = []

    def add(field: str | None) -> None:
        if field and field not in fields:
            fields.append(field)

    for child in ast.walk(node):
        if isinstance(child, ast.Subscript) and isinstance(child.value, ast.Name) and child.value.id in row_names:
            parent = parents.get(child)
            if not (isinstance(parent, ast.Subscript) and parent.value is child):
                add(_ast_string_constant(child.slice))
        elif (isinstance(child, ast.Attribute) and isinstance(child.value, ast.Name)
              and child.value.id in row_names and child.attr != "get"):
            add(child.attr)
        elif isinstance(child, ast.Call):
            if (isinstance(child.func, ast.Name) and child.func.id == "get" and len(child.args) >= 2
                    and isinstance(child.args[0], ast.Name) and child.args[0].id in row_names):
                add(_ast_string_constant(child.args[1]))
            elif (isinstance(child.func, ast.Attribute) and child.func.attr == "get"
                  and isinstance(child.func.value, ast.Name) and child.func.value.id in row_names
                  and child.args):
                add(_ast_string_constant(child.args[0]))
    return fields


def _target_row_field_is_plausible(row_node: ast.AST, row_names: set[str], target: dict[str, Any]) -> bool:
    fields = _ast_row_field_accesses(row_node, row_names)
    if fields:
        return len(fields) == 1 and _target_identity_field_plausible(fields[0], target)
    return isinstance(row_node, ast.Name) and row_node.id in row_names


def _ast_input_names(node: ast.AST) -> set[str]:
    """Input names used by one AST, excluding direct Call.func targets and lazy/comprehension locals."""
    call_func_ids = {
        id(child.func)
        for child in ast.walk(node)
        if isinstance(child, ast.Call) and isinstance(child.func, ast.Name)
    }
    names: set[str] = set()

    def walk(expr: ast.AST, bound: frozenset[str]) -> None:
        if isinstance(expr, ast.Name):
            if id(expr) not in call_func_ids and expr.id not in bound:
                names.add(expr.id)
            return
        if (isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name)
                and expr.func.id in {"map", "filter", "sum_by", "count_by", "dict_by"}
                and len(expr.args) == (4 if expr.func.id == "dict_by" else 3)
                and isinstance(expr.args[1], ast.Constant)
                and isinstance(expr.args[1].value, str)):
            walk(expr.args[0], bound)
            for template in expr.args[2:]:
                walk(template, bound | {expr.args[1].value})
            return
        for child in ast.iter_child_nodes(expr):
            if isinstance(child, ast.AST):
                walk(child, bound)

    walk(node, frozenset())
    local_names: set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            for generator in child.generators:
                local_names.update(_ast_pattern_names(generator.target))
    return names - local_names


def _ast_output_node_at_path(node: ast.AST, path: tuple[str, ...]) -> ast.AST | None:
    """The explicit literal-construction node for one compute output path."""
    cur = node
    for part in path:
        if isinstance(cur, ast.Dict):
            matched = False
            for key_node, value_node in zip(cur.keys, cur.values):
                if isinstance(key_node, ast.Constant) and key_node.value == part:
                    cur = value_node
                    matched = True
                    break
            if not matched:
                return None
        elif isinstance(cur, (ast.List, ast.Tuple)) and part.isdigit() and int(part) < len(cur.elts):
            cur = cur.elts[int(part)]
        else:
            return None
    return cur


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
        tree = parse_compute_expression(expression or "")
        rewritten = ast.fix_missing_locations(_NoneMissingGetRewrite().visit(tree))
        rewritten_expression = ast.unparse(rewritten)
        if rewritten_expression == expression:
            raise
        return evaluate(rewritten_expression, inputs)


_FABRICATED_CHOICE_SCALAR_RE = re.compile(
    r"^(?:[$€£¥]?\s?\d[\d,]*(?:\.\d+)?\s?(?:usd|eur|gbp|%)?|\d{4}-\d{1,2}-\d{1,2}|\d{1,2}/\d{1,2}/\d{2,4})$",
    re.I,
)


_CHOICE_BOUNDARY_WORDS = {
    "a", "an", "and", "are", "as", "between", "both", "by", "choose", "compare", "determine",
    "each", "for", "from", "in", "is", "of", "on", "or", "pick", "select", "the", "then", "to",
    "using", "versus", "vs", "which", "with", "interval", "intervals", "option", "options", "release", "version",
}


def _adjacent_choice_words(goal_text: str, start: int, end: int) -> tuple[str, str]:
    """Alphabetic/numeric words adjacent to one occurrence when separated only by whitespace."""
    previous = ""
    if start > 0 and goal_text[start - 1].isspace():
        pos = start
        while pos > 0 and goal_text[pos - 1].isspace():
            pos -= 1
        match = re.search(r"[A-Za-z0-9_]+$", goal_text[:pos])
        if match:
            previous = match.group(0).casefold()
    following = ""
    if end < len(goal_text) and goal_text[end:end + 1].isspace():
        match = re.match(r"\s*([A-Za-z0-9_]+)", goal_text[end:])
        if match:
            following = match.group(1).casefold()
    return previous, following


def _goal_verbatim_choice_label(value: Any, goal_text: str) -> bool:
    """A short finite choice label explicitly enumerated as a complete option in the goal."""
    if not isinstance(value, str):
        return False
    label = value.strip()
    if not (label and label == value and len(label) <= 80 and not _FABRICATED_CHOICE_SCALAR_RE.fullmatch(label)):
        return False
    goal = goal_text or ""
    for quoted in re.finditer(r"(['\"])(.*?)\1", goal, flags=re.S):
        if " ".join(quoted.group(2).split()) == label:
            return True
    for match in re.finditer(re.escape(label), goal):
        start, end = match.span()
        if start > 0 and (goal[start - 1].isalnum() or goal[start - 1] == "_"):
            continue
        if end < len(goal) and (goal[end:end + 1].isalnum() or goal[end:end + 1] == "_"):
            continue
        previous, following = _adjacent_choice_words(goal, start, end)
        if previous and previous not in _CHOICE_BOUNDARY_WORDS:
            continue
        if following and following not in _CHOICE_BOUNDARY_WORDS:
            continue
        return True
    return False


def _goal_choice_branches_valid(node: ast.IfExp, goal_text: str) -> bool:
    """Whether all conditional outcomes (2-way or chained N-way) are distinct, complete goal options."""
    _tests, terminals = _ProvenanceEvaluator._conditional_parts(node)
    if len(terminals) < 2:
        return False
    labels: list[str] = []
    for branch in terminals:
        if not isinstance(branch, ast.Constant) or not isinstance(branch.value, str):
            return False
        label = branch.value.strip()
        if not label or label != branch.value or not _goal_verbatim_choice_label(branch.value, goal_text):
            return False
        labels.append(label)
    return len(set(labels)) == len(labels)


def _guard_has_grounded_input(test: ast.AST, names: dict[str, str]) -> bool:
    return any(names.get(name) == "G" for name in _ast_input_names(test))


_NEGATED_CMP_OP: dict[type[ast.cmpop], type[ast.cmpop]] = {
    ast.Lt: ast.GtE,
    ast.LtE: ast.Gt,
    ast.Gt: ast.LtE,
    ast.GtE: ast.Lt,
    ast.Eq: ast.NotEq,
    ast.NotEq: ast.Eq,
}


def _const_comparable_val(
    expr: ast.AST,
    names: dict[str, str] | None = None,
    const_inputs: dict[str, Any] | None = None,
) -> tuple[str, Any] | None:
    """Resolve any operand that evaluates without reading grounded inputs via bounded `evaluate`.

    Returns `("const", val)` when evaluation against planner-constant-only bindings succeeds
    (including short-circuited expressions such as `(lo or b)` and input-free calls such as
    `size_bytes('1 B')`), `("invalid", None)` when an input-free/planner-constant operand fails
    evaluation or yields a non-finite/non-scalar value (fail closed), or `None` when evaluation
    genuinely requires grounded input(s).
    """
    used = _ast_input_names(expr)
    has_grounded = bool(names is not None and any(names.get(n) == "G" for n in used))
    if used and (names is None or const_inputs is None):
        return None
    if used and not has_grounded and not all(names.get(n) == "C" and n in const_inputs for n in used):
        return ("invalid", None)
    const_env = (
        {n: const_inputs[n] for n in used if names is not None and const_inputs is not None and names.get(n) == "C" and n in const_inputs}
        if used else {}
    )
    try:
        val = evaluate(ast.unparse(expr), const_env)
    except Exception:  # noqa: BLE001 - fails closed unless genuinely blocked on a missing grounded input
        return None if has_grounded else ("invalid", None)
    if val is None or isinstance(val, (bool, int, str)):
        return ("const", val)
    if isinstance(val, float) and math.isfinite(val):
        return ("const", val)
    return ("invalid", None)


_UNCONSTRAINED_GUARD_FUNCS = frozenset({"get", "first"})
_HOMOGENEOUS_DATE_DIFF_FUNCS = frozenset({"days_between", "date_diff_days"})
_HOMOGENEOUS_DATE_ISO_FUNCS = frozenset({"date_iso"})


def _grounded_ref_only(
    expr: ast.AST,
    names: dict[str, str],
    const_inputs: dict[str, Any] | None = None,
    container_inputs: frozenset[str] = frozenset(),
    allow_container_root: bool = False,
) -> bool:
    """Whether `expr` is a direct grounded data reference (`Name`/`Subscript`/`Attribute`/`get`/`first`)."""
    if isinstance(expr, ast.Name):
        if names.get(expr.id) != "G":
            return False
        if not allow_container_root and expr.id in container_inputs:
            return False
        return True
    if isinstance(expr, ast.Attribute):
        return _grounded_ref_only(expr.value, names, const_inputs, container_inputs, allow_container_root=True)
    if isinstance(expr, ast.Subscript):
        if not _grounded_ref_only(expr.value, names, const_inputs, container_inputs, allow_container_root=True):
            return False
        sl_const = _const_comparable_val(expr.slice, names, const_inputs)
        if sl_const is not None and sl_const[0] == "const":
            return True
        return _grounded_ref_only(expr.slice, names, const_inputs, container_inputs)
    if (isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) and expr.func.id == "where"
            and len(expr.args) == 4 and not expr.keywords and allow_container_root):
        # where(G, '<field>', '<op>', <const>) as the receiver of first(...)/[i]: a row selected from grounded
        # data is still an unconstrained grounded value (no range restriction for the SAT keys to miss).
        if not _grounded_ref_only(expr.args[0], names, const_inputs, container_inputs, allow_container_root=True):
            return False
        for arg in expr.args[1:]:
            ac = _const_comparable_val(arg, names, const_inputs)
            if ac is None or ac[0] != "const":
                return False
        return True
    if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) and expr.func.id in _UNCONSTRAINED_GUARD_FUNCS:
        if expr.keywords:
            return False
        has_g = False
        for idx, arg in enumerate(expr.args):
            ac = _const_comparable_val(arg, names, const_inputs)
            if ac is not None:
                if ac[0] == "invalid":
                    return False
                continue
            if not _grounded_ref_only(arg, names, const_inputs, container_inputs, allow_container_root=(idx == 0)):
                return False
            has_g = True
        return has_g
    return False


def _grounded_operand_kind(
    expr: ast.AST,
    names: dict[str, str],
    const_inputs: dict[str, Any] | None = None,
    source_paths_fn: Callable[[ast.AST], set[str] | None] | None = None,
    container_inputs: frozenset[str] = frozenset(),
) -> str | None:
    """Strictly whitelist grounded guard operands so no range-restricted function can violate SAT completeness.

    Returns:
    - `"any"` for unconstrained direct grounded references (`Name`, `Subscript`, `Attribute`, `get`, `first`, unary `+/-`),
    - `"date_diff"` for `days_between(g1, g2)` / `date_diff_days(g1, g2)` with TWO distinct-origin grounded refs,
    - `"date_iso"` for `date_iso(g)` on one grounded ref,
    - `None` to fail closed on all other expressions (including `len`, `size_bytes`, `BinOp`, etc.).
    """
    if _grounded_ref_only(expr, names, const_inputs, container_inputs):
        return "any"
    if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, (ast.UAdd, ast.USub)):
        return "any" if _grounded_ref_only(expr.operand, names, const_inputs, container_inputs) else None
    if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name):
        fname = expr.func.id
        if expr.keywords:
            return None
        if fname in _HOMOGENEOUS_DATE_DIFF_FUNCS:
            if len(expr.args) != 2:
                return None
            a0, a1 = expr.args[0], expr.args[1]

            def _date_arg_ok(arg: ast.AST) -> bool:
                # A direct grounded ref, optionally wrapped as `date_iso(...)` and/or `strptime(..., '<const fmt>')`
                # (the live planners' normal forms for ISO and site-specific date text).
                if (isinstance(arg, ast.Call) and isinstance(arg.func, ast.Name) and arg.func.id == "date_iso"
                        and len(arg.args) == 1 and not arg.keywords):
                    arg = arg.args[0]
                if (isinstance(arg, ast.Call) and isinstance(arg.func, ast.Name) and arg.func.id == "strptime"
                        and len(arg.args) == 2 and not arg.keywords):
                    fmt = _const_comparable_val(arg.args[1], names, const_inputs)
                    if not (fmt and fmt[0] == "const" and isinstance(fmt[1], str) and "%" in fmt[1]):
                        return False
                    arg = arg.args[0]
                return _grounded_ref_only(arg, names, const_inputs, container_inputs)

            if not (_date_arg_ok(a0) and _date_arg_ok(a1)):
                return None
            if ast.dump(a0, include_attributes=False) == ast.dump(a1, include_attributes=False):
                return None
            if source_paths_fn is not None:
                p0, p1 = source_paths_fn(a0), source_paths_fn(a1)
                if not p0 or not p1 or p0 == p1:
                    return None
            return "date_diff"
        if fname in _HOMOGENEOUS_DATE_ISO_FUNCS:
            if len(expr.args) != 1 or not _grounded_ref_only(expr.args[0], names, const_inputs, container_inputs):
                return None
            return "date_iso"
        if (fname in ("max", "min") and len(expr.args) == 1 and isinstance(expr.args[0], (ast.List, ast.Tuple))
                and 1 <= len(expr.args[0].elts) <= 8
                and len({ast.dump(e, include_attributes=False) for e in expr.args[0].elts}) == len(expr.args[0].elts)
                and all(_grounded_operand_kind(e, names, const_inputs, source_paths_fn, container_inputs) == "date_diff"
                        for e in expr.args[0].elts)):
            return "date_diff"  # the peer operand may not be one of its elements (checked per comparison)
        if fname == "len" and len(expr.args) == 1 and _grounded_count_source(
                expr.args[0], names, const_inputs, container_inputs):
            return "count"
    return None


_WHERE_OPS = frozenset({"==", "!=", "<", "<=", ">", ">=", "in", "contains", "startswith", "endswith"})


def _grounded_count_source(expr: ast.AST, names: dict[str, str], const_inputs: dict[str, Any] | None,
                           container_inputs: frozenset[str]) -> bool:
    """A list whose length is decided by receipt data: a direct grounded ref (never a planner-built container
    input) or `where(<grounded ref>, <const path>, <const op>, <const value>)` over one."""
    if _grounded_ref_only(expr, names, const_inputs, container_inputs):
        return True
    if not (isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) and expr.func.id == "where"
            and len(expr.args) == 4 and not expr.keywords):
        return False
    if not _grounded_ref_only(expr.args[0], names, const_inputs, container_inputs):
        return False
    consts = [_const_comparable_val(a, names, const_inputs) for a in expr.args[1:]]
    if any(c is None or c[0] != "const" for c in consts):
        return False
    path, op = consts[0][1], consts[1][1]
    return isinstance(path, str) and bool(path) and op in _WHERE_OPS


# `count OP k` forms that are pure existence tests on a non-negative integer count, normalised to `count > 0`
# (exists) or `count <= 0` (absent). Over a conjunction of only these two atoms per count, the real-valued
# solver and the true non-negative integer domain agree on satisfiability; any other count comparison fails closed.
_EXISTS_FORMS = {(ast.Gt, 0): True, (ast.GtE, 1): True, (ast.NotEq, 0): True,
                 (ast.Eq, 0): False, (ast.LtE, 0): False, (ast.Lt, 1): False}
_FLIPPED_CMP = {ast.Gt: ast.Lt, ast.GtE: ast.LtE, ast.Lt: ast.Gt, ast.LtE: ast.GtE, ast.Eq: ast.Eq, ast.NotEq: ast.NotEq}


def _existence_guard_constraint(test: ast.Compare, operands: list[ast.AST], operand_kinds: list[str],
                                names: dict[str, str], const_inputs: dict[str, Any] | None,
                                ) -> list[tuple[type[ast.cmpop], ast.AST, ast.AST]] | None:
    if len(test.ops) != 1 or sorted(operand_kinds) != ["const", "count"]:
        return None
    op_t = type(test.ops[0])
    if operand_kinds[0] == "count":
        count_expr, const_expr = operands
    else:
        const_expr, count_expr = operands
        op_t = _FLIPPED_CMP.get(op_t)
    cval = _const_comparable_val(const_expr, names, const_inputs)
    k = cval[1] if cval and cval[0] == "const" else None
    if op_t is None or isinstance(k, bool) or not isinstance(k, int):
        return None
    exists = _EXISTS_FORMS.get((op_t, k))
    if exists is None:
        return None
    zero = ast.Constant(value=0)
    return [(ast.Gt if exists else ast.LtE, count_expr, zero)]


_COUNT_PAIR_OPS = (ast.Lt, ast.LtE, ast.Gt, ast.GtE)


def _count_pair_constraint(test: ast.Compare, operands: list[ast.AST],
                           source_paths_fn: Callable[[ast.AST], set[str] | None] | None,
                           ) -> list[tuple[type[ast.cmpop], ast.AST, ast.AST]] | None:
    """`len(G1) <op> len(G2)` over two disjoint grounded containers ("which has more rows").

    Two non-negative, unbounded-above counts can always land on either side of an order comparison,
    so both outcomes stay reachable.  Equality is not a winner test and is refused, as is any pair
    sharing an origin.  `_goal_choice_ifexp_valid` refuses trees mixing these with count-vs-constant
    existence guards, whose 0 floor the SAT keys cannot see.
    """
    if len(test.ops) != 1 or not isinstance(test.ops[0], _COUNT_PAIR_OPS) or source_paths_fn is None:
        return None
    left, right = operands
    if ast.dump(left, include_attributes=False) == ast.dump(right, include_attributes=False):
        return None
    lp, rp = source_paths_fn(left.args[0]), source_paths_fn(right.args[0])
    if not lp or not rp:
        return None
    for a in lp:
        for b in rp:
            if a == b or a.startswith(b + ".") or b.startswith(a + "."):
                return None
    return [(type(test.ops[0]), left, right)]


def _is_count_pair(constraint: tuple[type[ast.cmpop], ast.AST, ast.AST]) -> bool:
    return all(isinstance(side, ast.Call) and isinstance(side.func, ast.Name) and side.func.id == "len"
               for side in constraint[1:])


def _collect_guard_constraints(
    test: ast.AST,
    names: dict[str, str],
    source_paths_fn: Callable[[ast.AST], set[str] | None] | None = None,
    const_inputs: dict[str, Any] | None = None,
    container_inputs: frozenset[str] = frozenset(),
) -> list[tuple[type[ast.cmpop], ast.AST, ast.AST]] | None:
    """Flatten a guard in grammar `Compare | UnaryOp(not single-op Compare) | BoolOp(and)` to atomic constraints."""
    if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And):
        if not test.values:
            return None
        out: list[tuple[type[ast.cmpop], ast.AST, ast.AST]] = []
        for sub in test.values:
            part = _collect_guard_constraints(sub, names, source_paths_fn, const_inputs, container_inputs)
            if part is None:
                return None
            out.extend(part)
        return out
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        if not isinstance(test.operand, ast.Compare) or len(test.operand.ops) != 1:
            return None
        part = _collect_guard_constraints(test.operand, names, source_paths_fn, const_inputs, container_inputs)
        if not part:
            return None
        neg_op = _NEGATED_CMP_OP.get(part[0][0])
        if neg_op is None:
            return None
        return [(neg_op, part[0][1], part[0][2])]
    if not isinstance(test, ast.Compare) or not test.ops or len(test.ops) != len(test.comparators):
        return None
    if not _guard_has_grounded_input(test, names):
        return None
    operands = [test.left, *test.comparators]
    operand_kinds: list[str] = []
    for expr in operands:
        cval = _const_comparable_val(expr, names, const_inputs)
        if cval is not None:
            if cval[0] == "invalid":
                return None
            operand_kinds.append("const")
            continue
        okind = _grounded_operand_kind(expr, names, const_inputs, source_paths_fn, container_inputs)
        if okind is None:
            return None
        operand_kinds.append(okind)
    # `date_iso(...)` and `days_between(...)`/`date_diff_days(...)` are allowed ONLY in homogeneous
    # comparisons where every operand in the Compare has that exact same kind (never mixed with
    # constants, unconstrained variables, or other typed calls).
    for special in ("date_iso", "date_diff"):
        if special in operand_kinds and any(k != special for k in operand_kinds):
            return None
    if operand_kinds == ["count", "count"]:
        return _count_pair_constraint(test, operands, source_paths_fn)
    if "count" in operand_kinds:
        return _existence_guard_constraint(test, operands, operand_kinds, names, const_inputs)
    constraints: list[tuple[type[ast.cmpop], ast.AST, ast.AST]] = []
    for op, left_expr, right_expr in zip(test.ops, operands, operands[1:]):
        op_t = type(op)
        if op_t not in _NEGATED_CMP_OP:
            return None
        if ast.dump(left_expr, include_attributes=False) == ast.dump(right_expr, include_attributes=False):
            return None
        if source_paths_fn is not None:
            lp = source_paths_fn(left_expr)
            rp = source_paths_fn(right_expr)
            if lp and rp and lp == rp:
                return None
        # `a >= max([a, b])` / `a <= min([a, b])` is decided by construction: no aggregate element may be its peer.
        for agg, peer in ((left_expr, right_expr), (right_expr, left_expr)):
            if (isinstance(agg, ast.Call) and isinstance(agg.func, ast.Name) and agg.func.id in ("max", "min")
                    and agg.args and isinstance(agg.args[0], (ast.List, ast.Tuple))):
                peer_dump = ast.dump(peer, include_attributes=False)
                peer_paths = source_paths_fn(peer) if source_paths_fn is not None else None
                for elt in agg.args[0].elts:
                    if ast.dump(elt, include_attributes=False) == peer_dump:
                        return None
                    if peer_paths and source_paths_fn is not None and source_paths_fn(elt) == peer_paths:
                        return None
        constraints.append((op_t, left_expr, right_expr))
    return constraints


def _python_numeric_gap(va: int | float, vb: int | float, cap: int) -> int | None:
    """Exact max strict `<` steps from va to vb across Python `int | float` (va < vb), or None if > cap."""
    vals: set[int | float] = set()
    lo_i = math.floor(va) + 1
    hi_i = math.ceil(vb) - 1
    if hi_i >= lo_i:
        if hi_i - lo_i + 1 >= cap:
            return None
        for k in range(lo_i, hi_i + 1):
            vals.add(k)
    try:
        fa = float(va)
    except OverflowError:
        # Both endpoints beyond finite float range (if they straddled it, integer count >= cap already returned None).
        return len(vals) + 1
    if not math.isfinite(fa):
        return len(vals) + 1
    cur = fa if fa > va else math.nextafter(fa, math.inf)
    while cur < vb and math.isfinite(cur):
        vals.add(cur)
        if len(vals) >= cap:
            return None
        nxt = math.nextafter(cur, math.inf)
        if nxt == cur:
            break
        cur = nxt
    return len(vals) + 1


def _constraints_satisfiable_for_keys(
    constraints: list[tuple[type[ast.cmpop], Any, Any, Any, Any]],
    _neq_depth: int = 0,
) -> bool:
    """Exact satisfiability check for a conjunction of linear-order/equality constraints over unconstrained
    Python scalar variables (`int | float | str | None`) and concrete scalar constants.

    Uses Floyd-Warshall over difference constraints (`<` weight -1, `<=` weight 0, `==` weight 0 both ways),
    domain compatibility across connected components, exact Python string (`""` min, `s + "\\x00"*k` gap)
    and numeric (`int | float` via `math.nextafter`) finite gaps, and recursive `!=` splitting into
    `(u < v) OR (u > v)`.
    """
    node_ids: dict[Any, int] = {}
    node_consts: dict[int, Any] = {}

    def _nid(key: Any, const_val: Any) -> int:
        idx = node_ids.get(key)
        if idx is None:
            idx = len(node_ids)
            node_ids[key] = idx
        if const_val is not None and idx not in node_consts:
            node_consts[idx] = const_val
        return idx

    edges: list[tuple[int, int, int]] = []
    order_edges: list[tuple[int, int]] = []
    neq_pairs: list[tuple[int, int]] = []

    for op_t, lk, rk, lconst, rconst in constraints:
        u = _nid(lk, lconst)
        v = _nid(rk, rconst)
        if op_t is ast.Lt:
            edges.append((u, v, -1))
            order_edges.append((u, v))
        elif op_t is ast.LtE:
            edges.append((u, v, 0))
            order_edges.append((u, v))
        elif op_t is ast.Gt:
            edges.append((v, u, -1))
            order_edges.append((v, u))
        elif op_t is ast.GtE:
            edges.append((v, u, 0))
            order_edges.append((v, u))
        elif op_t is ast.Eq:
            edges.append((u, v, 0))
            edges.append((v, u, 0))
        elif op_t is ast.NotEq:
            neq_pairs.append((u, v))
        else:
            return False

    n = len(node_ids)
    if n == 0:
        return True

    # Union-Find over order/equality-linked nodes to enforce domain compatibility.
    parent = list(range(n))

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: int, b: int) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[ra] = rb

    for u, v, _w in edges:
        _union(u, v)

    comp_domains: dict[int, set[str]] = {}
    comp_ordered: set[int] = {_find(u) for u, _v in order_edges}
    for idx, (_, val) in node_consts.items():
        dom = "none" if val is None else ("str" if isinstance(val, str) else "num")
        comp_domains.setdefault(_find(idx), set()).add(dom)
    for root, doms in comp_domains.items():
        if len(doms) > 1:
            return False
        if "none" in doms and root in comp_ordered:
            return False

    # In Python `str`, `""` is the global minimum and `s + "\x00"*k` has exact gap `k` above `s`.
    str_comps = {root for root, doms in comp_domains.items() if doms == {"str"}}
    comp_empty_node: dict[int, int] = {}
    for idx, (_, val) in list(node_consts.items()):
        if isinstance(val, str) and val == "":
            comp_empty_node[_find(idx)] = idx
    for root in str_comps:
        has_null_only = any(
            _find(idx) == root and isinstance(val, str) and all(ch == "\x00" for ch in val)
            for idx, (_, val) in node_consts.items()
        )
        if has_null_only and root not in comp_empty_node:
            v_idx = len(node_ids)
            node_ids[("__virtual_empty_str__", root)] = v_idx
            node_consts[v_idx] = ("const", "")
            parent.append(root)
            comp_empty_node[root] = v_idx
            n += 1

    INF = 10**9
    dist = [[0 if i == j else INF for j in range(n)] for i in range(n)]
    for u, v, w in edges:
        if w < dist[u][v]:
            dist[u][v] = w

    for root, empty_idx in comp_empty_node.items():
        for i in range(n):
            if _find(i) == root and 0 < dist[empty_idx][i]:
                dist[empty_idx][i] = 0

    const_items = list(node_consts.items())
    for idx_a, (u, (_, va)) in enumerate(const_items):
        for v, (_, vb) in const_items[idx_a + 1:]:
            if isinstance(va, (int, float)) and isinstance(vb, (int, float)):
                if va < vb:
                    if -1 < dist[u][v]:
                        dist[u][v] = -1
                    gap = _python_numeric_gap(va, vb, n + 1)
                    if gap is not None and gap < dist[v][u]:
                        dist[v][u] = gap
                elif va > vb:
                    if -1 < dist[v][u]:
                        dist[v][u] = -1
                    gap = _python_numeric_gap(vb, va, n + 1)
                    if gap is not None and gap < dist[u][v]:
                        dist[u][v] = gap
                else:
                    if 0 < dist[u][v]:
                        dist[u][v] = 0
                    if 0 < dist[v][u]:
                        dist[v][u] = 0
            elif isinstance(va, str) and isinstance(vb, str):
                if va < vb:
                    if -1 < dist[u][v]:
                        dist[u][v] = -1
                    if vb.startswith(va):
                        suffix = vb[len(va):]
                        if suffix and all(ch == "\x00" for ch in suffix):
                            gap = len(suffix)
                            if gap < dist[v][u]:
                                dist[v][u] = gap
                elif va > vb:
                    if -1 < dist[v][u]:
                        dist[v][u] = -1
                    if va.startswith(vb):
                        suffix = va[len(vb):]
                        if suffix and all(ch == "\x00" for ch in suffix):
                            gap = len(suffix)
                            if gap < dist[u][v]:
                                dist[u][v] = gap
                else:
                    if 0 < dist[u][v]:
                        dist[u][v] = 0
                    if 0 < dist[v][u]:
                        dist[v][u] = 0
            elif va is None and vb is None:
                if 0 < dist[u][v]:
                    dist[u][v] = 0
                if 0 < dist[v][u]:
                    dist[v][u] = 0
            else:
                neq_pairs.append((u, v))

    def _floyd_ok(mat: list[list[int]]) -> bool:
        for k in range(n):
            dk = mat[k]
            for i in range(n):
                dik = mat[i][k]
                if dik >= INF:
                    continue
                di = mat[i]
                for j in range(n):
                    if dk[j] < INF:
                        cand = dik + dk[j]
                        if cand < di[j]:
                            di[j] = cand
            if any(mat[i][i] < 0 for i in range(n)):
                return False
        return True

    if not _floyd_ok(dist):
        return False

    split_indices: list[int] = []
    for c_idx, (op_t, lk, rk, _lc, _rc) in enumerate(constraints):
        if op_t is not ast.NotEq:
            continue
        u, v = node_ids[lk], node_ids[rk]
        if dist[u][v] <= 0 and dist[v][u] <= 0:
            return False
        ru, rv = _find(u), _find(v)
        dom_u = comp_domains.get(ru, set())
        dom_v = comp_domains.get(rv, set())
        if ru == rv:
            if "none" in dom_u:
                return False
            split_indices.append(c_idx)
        elif dom_u and dom_v and dom_u == dom_v and dom_u != {"none"}:
            split_indices.append(c_idx)

    if not split_indices:
        return True
    if _neq_depth + len(split_indices) > 6:
        return False

    first_idx = split_indices[0]
    _op, lk, rk, lc, rc = constraints[first_idx]
    for replacement_op in (ast.Lt, ast.Gt):
        nxt_constraints = list(constraints)
        nxt_constraints[first_idx] = (replacement_op, lk, rk, lc, rc)
        if _constraints_satisfiable_for_keys(nxt_constraints, _neq_depth=_neq_depth + 1):
            return True
    return False


def _constraints_are_satisfiable(
    constraints: list[tuple[type[ast.cmpop], ast.AST, ast.AST]],
    source_paths_fn: Callable[[ast.AST], set[str] | None] | None = None,
    names: dict[str, str] | None = None,
    const_inputs: dict[str, Any] | None = None,
) -> bool:
    ast_items = []
    for op_t, le, re_ in constraints:
        lc = _const_comparable_val(le, names, const_inputs)
        rc = _const_comparable_val(re_, names, const_inputs)
        if (lc is not None and lc[0] == "invalid") or (rc is not None and rc[0] == "invalid"):
            return False
        ast_items.append((op_t, ast.dump(le, include_attributes=False), ast.dump(re_, include_attributes=False), lc, rc))
    if not _constraints_satisfiable_for_keys(ast_items):
        return False
    if source_paths_fn is not None:
        origin_items = []
        for op_t, le, re_ in constraints:
            lc = _const_comparable_val(le, names, const_inputs)
            rc = _const_comparable_val(re_, names, const_inputs)
            lp = source_paths_fn(le)
            rp = source_paths_fn(re_)
            lk = ("origin", frozenset(lp)) if lp else ("ast", ast.dump(le, include_attributes=False))
            rk = ("origin", frozenset(rp)) if rp else ("ast", ast.dump(re_, include_attributes=False))
            origin_items.append((op_t, lk, rk, lc, rc))
        if not _constraints_satisfiable_for_keys(origin_items):
            return False
    return True


def _guard_is_nontrivial_comparison(test: ast.AST, names: dict[str, str],
                                    source_paths_fn: Callable[[ast.AST], set[str] | None] | None = None,
                                    const_inputs: dict[str, Any] | None = None) -> bool:
    """Validate guard boolean grammar strictly and prove satisfiability of its comparison constraints."""
    constraints = _collect_guard_constraints(test, names, source_paths_fn, const_inputs)
    if not constraints:
        return False
    return _constraints_are_satisfiable(constraints, source_paths_fn, names, const_inputs)


def _goal_choice_ifexp_valid(node: ast.IfExp, names: dict[str, str], goal_text: str,
                             source_paths_fn: Callable[[ast.AST], set[str] | None] | None = None,
                             const_inputs: dict[str, Any] | None = None,
                             container_inputs: frozenset[str] = frozenset()) -> bool:
    """Structural floor for inheriting evidence into a planner-written goal-enumerated label choice."""
    if not _goal_choice_branches_valid(node, goal_text):
        return False

    # Verify every terminal branch is reachable along its actual true/false guard path in the IfExp tree.
    def _branch_reachable(false_lists: list[list[tuple[type[ast.cmpop], ast.AST, ast.AST]]],
                          true_required: list[tuple[type[ast.cmpop], ast.AST, ast.AST]]) -> bool:
        if not false_lists:
            return _constraints_are_satisfiable(true_required, source_paths_fn, names, const_inputs)
        if len(false_lists) > 6 or any(len(pl) > 8 for pl in false_lists):
            return False

        def _dfs(idx: int, acc: list[tuple[type[ast.cmpop], ast.AST, ast.AST]]) -> bool:
            if idx == len(false_lists):
                return _constraints_are_satisfiable(acc, source_paths_fn, names, const_inputs)
            for op_t, le, re_ in false_lists[idx]:
                neg_op = _NEGATED_CMP_OP.get(op_t)
                if neg_op is None:
                    continue
                nxt = [*acc, (neg_op, le, re_)]
                if _constraints_are_satisfiable(nxt, source_paths_fn, names, const_inputs) and _dfs(idx + 1, nxt):
                    return True
            return False

        return _dfs(0, list(true_required))

    guard_count = 0
    all_constraints: list[tuple[type[ast.cmpop], ast.AST, ast.AST]] = []

    def _walk_ifexp(
        expr: ast.AST,
        true_acc: list[tuple[type[ast.cmpop], ast.AST, ast.AST]],
        false_acc: list[list[tuple[type[ast.cmpop], ast.AST, ast.AST]]],
    ) -> bool:
        nonlocal guard_count
        if isinstance(expr, ast.IfExp):
            guard_count += 1
            if guard_count > 6:
                return False
            constraints = _collect_guard_constraints(expr.test, names, source_paths_fn, const_inputs, container_inputs)
            if not constraints or len(constraints) > 8 or not _constraints_are_satisfiable(constraints, source_paths_fn, names, const_inputs):
                return False
            all_constraints.extend(constraints)
            return (
                _walk_ifexp(expr.body, [*true_acc, *constraints], false_acc)
                and _walk_ifexp(expr.orelse, true_acc, [*false_acc, constraints])
            )
        return _branch_reachable(false_acc, true_acc)

    if not _walk_ifexp(node, [], []):
        return False
    pairs = [c for c in all_constraints if _is_count_pair(c)]
    if pairs:
        # Count pairs are only reachable-complete among themselves: any other constraint touching a count
        # (an existence floor, a constant bound) could make a branch dead without the SAT keys noticing.
        count_dumps = {ast.dump(side, include_attributes=False) for c in pairs for side in c[1:]}
        for c in all_constraints:
            if c in pairs:
                continue
            if any(isinstance(side, ast.Call) and isinstance(side.func, ast.Name) and side.func.id == "len"
                   or ast.dump(side, include_attributes=False) in count_dumps for side in c[1:]):
                return False
    return True


class _CompassProvenanceEvaluator(_ProvenanceEvaluator):
    """Compass provenance evaluator with a strictly validated goal-enumerated choice fallback."""

    def __init__(self, *args, container_inputs: frozenset[str] = frozenset(), **kwargs):
        super().__init__(*args, **kwargs)
        self._container_inputs = frozenset(container_inputs)

    def _ifexp_shape(self, node: ast.IfExp) -> Any:
        tests, terminals = _ProvenanceEvaluator._conditional_parts(node)
        is_goal_choice = _goal_choice_branches_valid(node, self.goal_text)
        has_cmp_or_bool_guard = any(
            isinstance(sub, (ast.Compare, ast.BoolOp))
            for test in tests
            for sub in ast.walk(test)
        )
        # Apply satisfiability and branch-reachability validation BEFORE accepting inherited
        # grounding for goal-enumerated string choices with comparison/boolean guards.
        if is_goal_choice and has_cmp_or_bool_guard:
            if not _goal_choice_ifexp_valid(node, self.names, self.goal_text, self._source_paths, self.inputs, self._container_inputs):
                return "U"
        shaped = super()._ifexp_shape(node)
        if _shape_grounded(shaped):
            return shaped
        # This fallback may never widen entity contestant/origin rules. For pure entity labels
        # ("Alpha Prime" vs "Beta Prime"), strict contestant validation remains mandatory; for
        # explicit goal-enumerated interval/category labels (e.g. "1.2.3_to_1.2.8"), every branch
        # must be a distinct verbatim goal option and every guard a nontrivial distinct-origin comparison.
        if not is_goal_choice or not _goal_choice_ifexp_valid(node, self.names, self.goal_text, self._source_paths, self.inputs, self._container_inputs):
            return shaped
        strict_valid = self._valid_goal_label_if(node)
        interval_labels = all(
            isinstance(branch, ast.Constant)
            and isinstance(branch.value, str)
            and re.fullmatch(r"[A-Za-z0-9._-]+_to_[A-Za-z0-9._-]+", branch.value.strip()) is not None
            for branch in terminals
        )
        entity_like_label = any(
            re.search(r"[A-Za-z]", str(branch.value))
            and not re.search(r"[0-9_]", str(branch.value))
            and str(branch.value).strip().casefold() not in {"high", "higher", "low", "lower", "yes", "no", "true", "false"}
            for branch in terminals
            if isinstance(branch, ast.Constant)
        )
        # Status labels chosen by a validated existence guard ("present"/"absent" on a grounded listing) name no
        # contestant entity, so there is nothing for the contestant binding check to bind them to.
        existence_only = bool(tests) and all(
            isinstance(test, ast.Compare) and len(test.ops) == 1
            and any(isinstance(side, ast.Call) and isinstance(side.func, ast.Name) and side.func.id == "len"
                    for side in (test.left, *test.comparators))
            and any(isinstance(side, ast.Constant) for side in (test.left, *test.comparators))
            for test in tests)
        needs_strict = not existence_only and (
            entity_like_label or (not interval_labels and self._requires_contestant_comparison_validation(node)))
        if needs_strict and not strict_valid:
            return shaped
        terminal, guards, resolved = self._selected_conditional_terminal(node)
        if not resolved or terminal is None or not isinstance(terminal, ast.Constant):
            return shaped
        guard_shapes = [self.shape(guard) for guard in guards]
        if guard_shapes and all(_shape_grounded(shape) for shape in guard_shapes):
            return _derive(guard_shapes)
        return shaped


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
        max_parallel: int = DEFAULT_MAX_PARALLEL,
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
        self._read_target_failure_counts: dict[str, int] = {}
        self._read_target_absent_keys: set[str] = set()
        self._read_target_external_blocked_keys: set[str] = set()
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
        self._current_goal_spec: GoalSpec | None = None
        self._abstain_audit_attempts = 0
        self._max_abstain_audits = 1
        self._abstain_audit_active = False
        self._abstain_audit_started_monotonic = 0.0
        self._abstain_audit_deadline_monotonic = 0.0
        self._abstain_audit_action_start = 0
        self._abstain_audit_followup_turns = 0
        self._abstain_audit_metadata: dict[str, Any] | None = None
        self._diagnostic_counts: dict[str, int] = {}
        self._unparameterisable_actions: set[tuple[str, str]] = set()
        self._replay_contract_validation = False
        self._resolved_call_action_ids: dict[str, str] = {}
        self._call_action_resolved_params: dict[str, dict[str, Any]] = {}
        self._call_action_contract_keys: dict[str, str] = {}
        self._leaf_attempt_audits: list[dict[str, Any]] = []
        self._leaf_attempt_audit_seq = 0
        self._readonly_retries_used = 0
        self._readonly_retried_action_ids: set[str] = set()
        self._planner_retries_used = 0
        self._adaptive_low_first_attempt = False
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
        self._raw_final_texts: dict[int, str] = {}
        self._prewarm_started = False

        # Host-driven interactive sessions are optional and independent of the planner-driven
        # run() path. One engine carries at most one interactive session at a time.
        self._interactive_state: dict[str, Any] | None = None

    # ------------------------------------------------------------------ public

    def _turn1_automap_overlap_candidates(self, spec: GoalSpec) -> list[tuple[str, str]]:
        """Explicit HTTPS goal URLs worth overlapping with the first planner call."""
        if self.complete is not _default_complete or self.solve_step is not scriptgen.solve_step:
            return []
        if not self._registry_uses_verified_readonly_automap() or external_commit_intent(spec.goal):
            return []
        operator_hosts = self._active_operator_hosts()
        scope = self._granted_scope
        candidates: list[tuple[str, str]] = []
        seen: set[str] = set()
        for match in _GOAL_URL_RE.finditer(spec.goal or ""):
            url = match.group(0).rstrip(".,;:!?")
            if not url.casefold().startswith("https://"):
                continue
            try:
                host = canonical_site(urlparse(url).netloc)
            except (TypeError, ValueError):
                continue
            if host in seen or not operator_host_allowed(host, operator_hosts):
                continue
            probe = CompassAction(type="ensure_map", id="turn1-automap-probe", host=host, start_url=url)
            probe_payload = probe.to_dict()
            probe_payload.update({"host": host, "site": host, "start_url": url})
            if scope is not None and check_scope(probe_payload, scope):
                continue
            try:
                report = self.registry.inspect_site(host, refresh=True, allowed_hosts=operator_hosts)
            except Exception:  # noqa: BLE001 - local inspection failure means no speculative network work
                continue
            if report.mapped:
                continue
            seen.add(host)
            candidates.append((host, url))
            if len(candidates) >= 2:
                break
        return candidates

    def _start_turn1_automap_overlap(self, spec: GoalSpec) -> list[Future]:
        """Start bounded, tracked first-contact mapping/prewarm work beside planner Turn 1."""
        futures: list[Future] = []
        operator_hosts = self._active_operator_hosts()
        for host, url in self._turn1_automap_overlap_candidates(spec):
            def overlap_job(host: str = host, url: str = url) -> None:
                try:
                    self._prewarm_started = True
                    runtime.prewarm_worker()
                except Exception:  # noqa: BLE001 - prewarm is opportunistic
                    pass
                try:
                    self.registry.ensure_map(host, url, allowed_hosts=operator_hosts)
                except Exception:  # noqa: BLE001 - the planner's explicit ensure_map remains authoritative
                    pass

            try:
                futures.append(self._submit_tracked(overlap_job, f"turn-1 prewarm/automap {host}", check_deadline=False))
            except DeadlineExceeded:
                break
        return futures

    def _join_turn1_automap_overlap(self, futures: list[Future]) -> None:
        """Join speculative Turn-1 work before any planned action can execute."""
        for future in futures:
            try:
                remaining = (self._deadline - time.monotonic()) if self._deadline is not None else None
                timeout = max(0.0, min(2.0, remaining)) if remaining is not None else 2.0
                future.result(timeout=timeout)
            except FutureTimeoutError:
                continue  # keep running future tracked in self._inflight for _stop_and_join_workers
            except Exception:  # noqa: BLE001 - speculative work is best-effort and carries no evidence
                pass
            if future.done():
                self._settle(future)
        if futures and self._prewarm_started:
            wait_prewarm = getattr(runtime, "wait_prewarm", None)
            if callable(wait_prewarm):
                remaining = (self._deadline - time.monotonic()) if self._deadline is not None else None
                timeout = max(0.0, min(2.0, remaining)) if remaining is not None else 2.0
                try:
                    finished = wait_prewarm(timeout=timeout)
                except Exception:  # noqa: BLE001 - best-effort prewarm join
                    finished = True
                if finished is not False:
                    self._prewarm_started = False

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
                overlap_futures = self._start_turn1_automap_overlap(spec) if tracker.turns == 1 else []
                try:
                    try:
                        actions = self._plan(spec)
                    finally:
                        self._join_turn1_automap_overlap(overlap_futures)
                except DeadlineExceeded:
                    raise
                except Exception as e:  # noqa: BLE001 - provider/parse failure becomes a bounded run result
                    if self._time_expired():
                        raise DeadlineExceeded(self._timeout_reason()) from e
                    if isinstance(e, (StopIteration, IndexError)) and self._last_finish_refusal_reason:
                        audited = self._run_abstain_audit(self._last_finish_refusal_reason)
                        if audited is not None:
                            audited.latency_s = time.perf_counter() - started
                            return audited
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
        self._current_goal_spec = spec
        self._max_abstain_audits = int(spec.max_abstain_audits)
        if os.environ.get("ATLAS_ABSTAIN_AUDITOR", "1").strip().casefold() in {"0", "false", "no", "off"}:
            self._max_abstain_audits = 0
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
        unjoined = self._stop_and_join_workers() if (self._inflight or self._prewarm_started) else 0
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
        for url in (list(public.get("operator_scope_violation_urls") or [])
                    + list(evidence.get("operator_scope_violation_urls") or [])):
            entries.append(("visited_urls", url))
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
        if action.type == "compute" and record.get("status") == "ok" and record.get("grounded") is False:
            payload["hint"] = (
                "compute output is UNGROUNDED because inputs contained literals instead of @step.output refs; "
                "compass_finish will refuse this output — re-run compass_compute using @step.output refs."
            )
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

    def _maybe_save_partial_leaf_specs(self) -> None:
        """Persist verified read-only leaf-step specs even when the run did not complete.

        Full plan records only exist for completed grounded runs. A failed or abstained run can still
        leave verified leaf steps whose scripts sit in the exact script cache; on a later attempt of
        this exact goal the planner is shown the specs and can re-emit a leaf verbatim, so exact replay
        re-verifies the live page with zero leaf model calls instead of paying for a fresh write plus
        verification. Strictly additive: nothing is ever trusted without re-execution and re-verification,
        and the same write/audit gates as full plan saving apply.
        """
        try:
            if not self._plan_reuse_enabled or self._plan_reuse_key is None:
                return
            if self._run_contains_write_step():
                return
            if any(self._receipt_write_or_audit_unsafe(receipt) for receipt in self.receipts):
                return
            if any(not audit.get("clean") for audit in self._leaf_attempt_audits):
                return
            specs: list[dict[str, Any]] = []
            for trace in self.traces:
                if trace.action_type != "run_step" or not isinstance(trace.action, dict):
                    continue
                if trace.status != "ok":
                    continue
                receipt = trace.receipt if isinstance(trace.receipt, dict) else {}
                if receipt.get("verified") is not True or not receipt.get("ok"):
                    continue
                effect = str(receipt.get("effect_class") or trace.action.get("effect_class") or "read_only")
                kind = str(trace.action.get("task_kind") or "extract_value")
                if kind == "mutate" or effect != "read_only":
                    continue
                payload = self._canonical_action_payload(trace.action)
                if payload is None:
                    continue
                spec = {key: payload[key] for key in
                        ("type", "task", "site", "start_url", "task_kind", "effect_class",
                         "output_schema", "postcondition", "answer_format", "session", "auth_state")
                        if payload.get(key) not in (None, [], {})}
                spec["type"] = "run_step"
                if spec.get("task") and spec.get("start_url"):
                    specs.append(spec)
            if not specs:
                return
            plan_cache.save_partial(self._plan_reuse_key, specs)
        except Exception:  # noqa: BLE001 - strictly an optimization, never affects the run
            return

    def _reusable_partial_leaf_specs(self) -> list[dict[str, Any]]:
        """Verified leaf specs from earlier attempts of this exact goal/scope, for planner reuse."""
        try:
            key_marker = plan_cache.key_digest(self._plan_reuse_key) if self._plan_reuse_key else None
        except Exception:  # noqa: BLE001
            return []
        cached = getattr(self, "_partial_leaf_specs_memo", None)
        if isinstance(cached, tuple) and cached[0] == key_marker:
            return list(cached[1])
        specs: list[dict[str, Any]] = []
        try:
            if key_marker and self._plan_reuse_enabled and self._plan_reuse_status != "hit":
                record = plan_cache.load_partial(self._plan_reuse_key)
                for spec in (record or {}).get("leaf_specs") or []:
                    if not isinstance(spec, dict):
                        continue
                    # Defense in depth: never suggest a writable or unverifiable leaf shape, whatever
                    # earlier code or a hand-edited cache file stored.
                    if str(spec.get("task_kind") or "extract_value") == "mutate":
                        continue
                    if str(spec.get("effect_class") or "read_only") != "read_only":
                        continue
                    if not spec.get("task") or not spec.get("start_url"):
                        continue
                    specs.append({key: spec[key] for key in
                                  ("task", "site", "start_url", "task_kind", "output_schema",
                                   "postcondition", "answer_format")
                                  if spec.get(key) not in (None, [], {})})
        except Exception:  # noqa: BLE001
            specs = []
        specs = specs[:8]
        self._partial_leaf_specs_memo = (key_marker, specs)
        return list(specs)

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
                    if created_action_id:
                        created_sig = created.get("signature") if isinstance(created.get("signature"), dict) else {}
                        declared_params = parsed.params or self._create_action_params.get(parsed.id) or {}
                        converted = {
                            "type": "call_action",
                            "id": parsed.id,
                            "action_id": created_action_id,
                            "params": _created_action_call_params(created_sig, declared_params),
                            "task_kind": "extract_value",
                            "effect_class": "read_only",
                        }
                        if isinstance(created_sig.get("param_aliases"), dict) and created_sig.get("param_aliases"):
                            converted["param_aliases"] = copy.deepcopy(created_sig["param_aliases"])
                            converted["fixed_params"] = copy.deepcopy(created_sig.get("fixed_params") or {})
                        converted["contract_key"] = str(created_sig.get("contract_key") or "")
                        if parsed.auth_state:
                            # The auth-qualified action_id alone is not enough: call_action validates that
                            # its explicit auth_state agrees with that key before execution.
                            converted["auth_state"] = parsed.auth_state
                        if payload.get("depends_on"):
                            converted["depends_on"] = list(payload.get("depends_on") or [])
                    else:
                        # A fresh read is cacheable only through the leaf's explicit record-identity
                        # contract. Compass deliberately does not infer identity from URLs or page text.
                        receipt_probe = trace.receipt if isinstance(trace.receipt, dict) else {}
                        expected_params = copy.deepcopy(self._create_action_params.get(parsed.id) or parsed.params or {})
                        pinned_identity = plan_cache.validate_record_identity(
                            receipt_probe.get("record_identity"),
                            expected_params=expected_params,
                            final_url=receipt_probe.get("final_url"),
                        )
                        if pinned_identity is None:
                            self._plan_save_ineligibility = "create_action_not_callable"
                            return False
                        if self._unaudited_physical_map:
                            self._plan_save_ineligibility = "unaudited_physical_map"
                            return False
                        converted = copy.deepcopy(payload)
                        converted["type"] = "run_step"
                        converted.pop("action_id", None)
                        converted["fresh_read_replay"] = True
                        converted["pinned_record_identity"] = copy.deepcopy(pinned_identity)
                        converted["expected_params"] = copy.deepcopy(expected_params)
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
                    if parsed.type == "call_action":
                        pinned_contract_key = self._call_action_contract_keys.get(parsed.id)
                        if pinned_contract_key is None:
                            # create_action conversions pin from the signature they created rather than
                            # from call-action preparation state.
                            if "contract_key" not in payload:
                                self._plan_save_ineligibility = "call_action_contract_key_missing"
                                return False
                        else:
                            payload["contract_key"] = pinned_contract_key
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
            if typ == "call_action" and "contract_key" not in action:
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

    @staticmethod
    def _fresh_read_record_identity_mismatch(action: CompassAction, public: dict[str, Any]) -> bool:
        """Whether a replayed fresh read failed to re-prove the pinned leaf-owned record identity."""
        if action.type != "run_step" or not isinstance(action.raw, dict) or action.raw.get("fresh_read_replay") is not True:
            return False
        expected_params = action.raw.get("expected_params")
        if not isinstance(expected_params, dict) or not expected_params:
            return True
        public = public if isinstance(public, dict) else {}
        return not plan_cache.record_identity_matches(
            action.raw.get("pinned_record_identity"),
            public.get("record_identity"),
            expected_params=expected_params,
            final_url=public.get("final_url"),
        )

    def _replay_action_ok(self, action: CompassAction) -> bool:
        rec = self.values.get(action.id)
        if not isinstance(rec, dict) or rec.get("status") != "ok":
            return False
        if action.type in LEAF_ACTION_TYPES and rec.get("verified") is not True:
            return False
        if action.type == "compute" and rec.get("error"):
            return False
        return True

    @staticmethod
    def _strict_output_reference(token: str, leaf_id: str) -> bool:
        parts = token.strip().lstrip("@").split(".")
        return len(parts) >= 2 and parts[0] == leaf_id and parts[1] in ("output", "result", "value")

    @classmethod
    def _reference_occurrences(cls, value: Any) -> list[tuple[str, bool]]:
        occurrences: list[tuple[str, bool]] = []
        if isinstance(value, dict):
            if isinstance(value.get("$ref"), str):
                occurrences.append((value["$ref"], set(value) == {"$ref"}))
                if set(value) == {"$ref"}:
                    return occurrences
            for child in value.values():
                occurrences.extend(cls._reference_occurrences(child))
            return occurrences
        if isinstance(value, list):
            for child in value:
                occurrences.extend(cls._reference_occurrences(child))
            return occurrences
        if isinstance(value, str):
            exact = _REF_EXACT_RE.match(value.strip())
            if exact:
                occurrences.append((exact.group(1), True))
            for match in _REF_TEMPLATE_RE.finditer(value):
                occurrences.append((match.group(1), False))
        return occurrences

    @staticmethod
    def _contains_literal_value(value: Any, expected: Any) -> bool:
        if isinstance(value, dict):
            if set(value) == {"$ref"}:
                return False
            return any(CompassEngine._contains_literal_value(k, expected) or
                       CompassEngine._contains_literal_value(v, expected) for k, v in value.items())
        if isinstance(value, (list, tuple)):
            return any(CompassEngine._contains_literal_value(v, expected) for v in value)
        if _same_value(value, expected):
            return True
        return isinstance(value, str) and isinstance(expected, str) and bool(expected.strip()) and expected in value

    @staticmethod
    def _replay_action_staleness_values(action: CompassAction) -> tuple[Any, ...]:
        return (action.host, action.site, action.start_url, action.task, action.output_schema,
                action.postcondition, action.inputs, action.params, action.action_id, action.result,
                action.expression)

    def _cached_leaf_output_change_is_safe(self, leaf_id: str, expected: Any,
                                           downstream: list[CompassAction]) -> bool:
        """Changed replay output is safe only when every direct use is a fresh exact output reference."""
        saw_consumer = False
        for action in downstream:
            for value in self._replay_action_staleness_values(action):
                for token, exact_reference in self._reference_occurrences(value):
                    root = token.strip().lstrip("@").split(".", 1)[0]
                    if root != leaf_id:
                        continue
                    if not exact_reference or not self._strict_output_reference(token, leaf_id):
                        return False
                    saw_consumer = True
                if self._contains_literal_value(value, expected):
                    return False
        return saw_consumer

    def _execute_replayed_plan(self, record: dict[str, Any], tracker: BudgetTracker,
                               *, action_policy: Callable[[CompassAction], str | None] | None = None) -> CompassResult:
        parts = self._valid_cached_plan(record)
        if parts is None:
            raise PlanReplayError("cached plan record is malformed")
        raw_actions, raw_finish, _versions = parts
        actions, finish = self._namespaced_plan_actions(raw_actions, raw_finish)
        positions = {action.id: index for index, action in enumerate(actions)}
        for action in actions:
            if action.type == "ensure_map":
                action.stale = False
                if isinstance(action.raw, dict):
                    action.raw["stale"] = False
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
        self._replay_contract_validation = True
        try:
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
                prepared_specs.update(self._execute_ready(ready, tracker))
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
                    if (public or self._replay_action_ok(action)) and self._receipt_replay_write_or_audit_unsafe(public):
                        raise PlanReplayError(
                            f"replayed read-only leaf {action.id} observed a write side effect or an incomplete request audit",
                            action=action, spec=spec, receipt=public,
                        )
                # Astra round-3 ordering rule: every receipt in this parallel batch has passed the
                # write/request-audit check above before any target-identity mismatch may fall back.
                for action in ready:
                    if action.type not in LEAF_ACTION_TYPES:
                        continue
                    trace = next((t for t in reversed(self.traces) if t.action_id == action.id), None)
                    public = trace.receipt if trace is not None and isinstance(trace.receipt, dict) else {}
                    if self._fresh_read_record_identity_mismatch(action, public):
                        spec = prepared_specs.get(action.id)
                        raise PlanReplayError(
                            f"replayed fresh-read leaf {action.id} resolved to a different record; falling back to planning",
                            action=action, spec=spec, receipt=public,
                        )
                for action in ready:
                    if not self._replay_action_ok(action):
                        rec = self.values.get(action.id) or {}
                        trace = next((t for t in reversed(self.traces) if t.action_id == action.id), None)
                        trace_error = str((trace.error if trace is not None else rec.get("error")) or "")
                        budget_skip = "step budget exhausted before execution" in trace_error or "time budget exhausted" in trace_error
                        detail = "; " + trace_error[:240] if trace_error else ""
                        raise PlanReplayError(
                            f"replayed {action.type} {action.id} was not verified/ok "
                            f"(status {rec.get('status') or 'missing'}){detail}",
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
                        downstream = actions[positions.get(action.id, -1) + 1:] + [finish]
                        if (self._plan_trust_domain != plan_cache.AUTONOMOUS_TRUST_DOMAIN
                                or not self._cached_leaf_output_change_is_safe(action.id, expected, downstream)):
                            raise PlanReplayError(
                                f"replayed leaf {action.id} output changed; later cached steps may embed literals derived from it"
                            )
                pending = [action for action in pending if action.id not in executed_ids]
        finally:
            self._replay_contract_validation = False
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
            "_resolved_call_action_ids", "_call_action_resolved_params", "_call_action_contract_keys",
            "_forced_action_shapes", "_call_action_changed_params", "_created_action_signatures",
            "_create_action_ids", "_create_action_params", "_create_action_prior_ids",
            "_create_action_prior_bindings",
            "_blocked_hosts",
            "_read_target_external_blocked_keys",
            "_read_target_absent_keys",
            "_read_target_failure_counts",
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
        terminal.metadata["plan_hit"] = True
        terminal.metadata["plan_replay_status"] = "completed"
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

    def _submit_tracked(self, fn: Callable[[], Any], what: str, spec: StepSpec | None = None, *,
                        check_deadline: bool = True) -> Future:
        """Start one blocking worker call; it stays tracked until its result is consumed."""
        if not self._accepting:
            raise DeadlineExceeded(f"{self._timeout_reason()}; not accepting new work ({what})")
        if check_deadline:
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
        if self._prewarm_started:
            wait_prewarm = getattr(runtime, "wait_prewarm", None)
            if callable(wait_prewarm):
                try:
                    finished = wait_prewarm(timeout=max(0.0, grace_deadline - time.monotonic()))
                except Exception:  # noqa: BLE001
                    finished = True
                if finished is False:
                    unjoined += 1
                    self.errors.append("runtime prewarm worker still running after the late-join grace cap")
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
        retryable_first_adaptive = (
            self._planner_retries_used == 0
            and self._planner_attempts == 1
            and isinstance(error, llm.CallFailed)
            and self._adaptive_low_first_attempt
        )
        if not self._planner_error_is_timeout(error) and not retryable_first_adaptive:
            return False
        if self._planner_retries_used >= 1:
            return False
        if not retryable_first_adaptive and not getattr(diag, "auto_retry_readonly", False):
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

    def _planner_model_for_call(self) -> Any:
        """Adaptive first-turn effort for the default Sol planner configuration.

        Turn 1 usually only emits the initial leaf/compute/finish skeleton, so low effort is enough.
        Any physical retry or later turn uses the configured medium default. Explicit non-medium
        effort choices and models with constrained effort support are never rewritten.
        """
        if os.environ.get("ATLAS_COMPASS_ADAPTIVE_EFFORT", "1").strip().casefold() in {"0", "false", "no", "off"}:
            return self.compass_model
        if self._planner_attempts:
            return self.compass_model
        try:
            parsed = providers.parse_model_spec(self.compass_model)
        except Exception:  # noqa: BLE001 - unknown planner specs pass through unchanged
            return self.compass_model
        if parsed.provider != "openai" or parsed.model not in ("gpt-6.1-sol", "gpt-6.2-sol"):
            return self.compass_model
        if (parsed.effort or "medium") != "medium":
            return self.compass_model
        if isinstance(self.compass_model, providers.ModelSpec):
            return providers.ModelSpec(parsed.provider, parsed.model, "low")
        return f"openai:{parsed.model}@low"

    def _plan(self, spec: GoalSpec) -> list[CompassAction]:
        if self._planner_attempts >= spec.sanity_max_turns:
            raise PlannerCallBudgetExceeded(
                f"planner physical call budget exhausted ({self._planner_attempts}/{spec.sanity_max_turns})"
            )
        prompt = self._planner_prompt(spec)
        remaining = self._require_time("planner call")
        timeout_s = max(0.001, min(self.planner_timeout_s, remaining))
        remaining_attempts = max(1, int(spec.sanity_max_turns) - int(self._planner_attempts))
        # Adaptive Turn-1 low effort is a probe of the first physical HTTP attempt only. Give that
        # probe no internal retry budget; a retryable failure is retried by the planner retry path at
        # the configured effort instead of silently repeating low-effort provider work.
        call_model = self._planner_model_for_call()
        model_is_low = (
            (isinstance(call_model, providers.ModelSpec) and str(call_model.effort or "").casefold() == "low")
            or "@low" in str(call_model).casefold()
        )
        adaptive_first_attempt = self._planner_attempts == 0 and model_is_low
        self._adaptive_low_first_attempt = adaptive_first_attempt
        call_kwargs = {}
        if _callable_accepts_kwarg(self.complete, "max_attempts"):
            call_kwargs["max_attempts"] = 1 if adaptive_first_attempt else remaining_attempts
        try:
            response = self.complete(call_model, _planner_system_prompt(), prompt, json_schema=None,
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

    @classmethod
    def _receipt_user_action_cause(cls, receipt: dict[str, Any]) -> str | None:
        """Typed human-action gate carried by one receipt (CAPTCHA/challenge/sign-in), or None.

        Inspects only typed gate fields (`status`, `external`, `external_block_gate`,
        `external_block`, and explicit challenge booleans) — never arbitrary error tracebacks.
        """
        if not isinstance(receipt, dict):
            return None
        status = str(receipt.get("status") or "").strip().casefold()
        raw = receipt.get("raw_contract") if isinstance(receipt.get("raw_contract"), dict) else {}
        texts: list[str] = []

        def add_text(value: Any) -> None:
            if isinstance(value, str) and value.strip():
                texts.append(value.strip())

        add_text(receipt.get("external"))
        add_text(raw.get("external"))
        for gate in (receipt.get("external_block_gate"), raw.get("external_block_gate")):
            if isinstance(gate, dict):
                add_text(gate.get("kind"))
                add_text(gate.get("reason"))
                for key in ("captcha_detected", "turnstile_detected", "human_verification_required"):
                    if gate.get(key) is True:
                        texts.append(key.replace("_", " "))
        for container in (receipt.get("evidence"), raw.get("evidence")):
            if not isinstance(container, dict):
                continue
            block = container.get("external_block")
            if isinstance(block, dict):
                add_text(block.get("kind"))
                add_text(block.get("reason"))
            for key in ("captcha_detected", "turnstile_detected", "human_verification_required"):
                if container.get(key):
                    texts.append(key.replace("_", " "))
        combined = " ".join(texts)
        if status != "needs_sign_in" and not _USER_ACTION_EXTERNAL_RE.search(combined):
            return None
        external_cause = cls._receipt_external_block_cause(receipt)
        if external_cause and external_cause != "external":
            return external_cause
        first_gate = next((text for text in texts if text), None)
        if first_gate:
            return first_gate
        if status == "needs_sign_in":
            for error in receipt.get("errors") or []:
                if isinstance(error, str) and error.strip():
                    return error.strip()
            return "sign-in required"
        return external_cause or "user action required"

    def _all_attempts_user_action_blocked(self) -> tuple[bool, str | None]:
        """Whether every dispatched leaf attempt stopped at a human-only access gate."""
        if not self.receipts or any(not isinstance(receipt, dict) for receipt in self.receipts):
            return False, None
        causes: list[str] = []
        for receipt in self.receipts:
            if receipt.get("ok") is True:
                return False, None
            cause = self._receipt_user_action_cause(receipt)
            if cause is None:
                return False, None
            causes.append(cause)
        if not causes:
            return False, None
        reason = next((cause for cause in causes if cause != "user action required"), causes[0])
        return True, _clip_text(reason, 500)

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

    def _turn1_site_inventory(self, spec: GoalSpec) -> dict[str, Any]:
        """Compact local host detail available before the first planner round-trip.

        ``inspect_site`` is a local store/catalog read by contract.  This preload never calls
        ``ensure_map`` and never performs network I/O; it covers at most six explicitly in-scope
        goal hosts and uses the anonymous key only (planner-selected auth states are not guessed).
        """
        if self.planner_calls or self.traces:
            return {}
        inventory: dict[str, Any] = {}
        scope = self._granted_scope
        for host in sorted(goal_hosts(spec.goal))[:6]:
            if (not self._reads_unrestricted and scope is not None and scope.hosts is not None
                    and host not in scope.hosts):
                continue
            try:
                report = self.registry.inspect_site(host)
                if hasattr(report, "to_dict"):
                    body = report.to_dict()
                elif isinstance(report, dict):
                    body = report
                else:
                    body = {"output": report}
                compact = self._compact_inspect_site_output(body)
                if compact:
                    compact["auth_state"] = compact.get("auth_state") or "anon"
                    inventory[host] = compact
            except Exception as exc:  # noqa: BLE001 - inventory is advisory; planning remains the authority
                inventory[host] = {"inspect_error": type(exc).__name__}
        return inventory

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

        def read_target_row(key: str) -> dict[str, Any] | None:
            try:
                site, start_url, task_kind, targets, _auth_state = json.loads(key)
            except (TypeError, ValueError, json.JSONDecodeError):
                return None
            return {
                "site": site,
                "start_url": _clip_text(start_url, _PLANNER_FINAL_URL_MAX_CHARS),
                "task_kind": task_kind,
                "targets": targets,
            }

        repeated_read_targets = []
        for key, count in sorted(self._read_target_failure_counts.items(), key=lambda item: (-item[1], item[0]))[:8]:
            row = read_target_row(key)
            if row is None:
                continue
            row["failure_or_abstain_count"] = count
            row["guidance"] = ("do not rephrase this target lookup again; use verified rows/compute absence evidence, "
                               "a materially different evidence path, or abstain")
            repeated_read_targets.append(row)
        verified_absent_targets = []
        for key in sorted(self._read_target_absent_keys)[:8]:
            row = read_target_row(key)
            if row is None:
                continue
            row["guidance"] = "verified absence is terminal for this target; compute/finish or abstain from it"
            verified_absent_targets.append(row)
        site_inventory = self._turn1_site_inventory(spec)
        ctx = {
            "goal": spec.goal,
            "commit_approved": bool(spec.commit_approved),
            "budgets": {"no_progress_turns": spec.no_progress_turns, "max_time_s": spec.max_time_s,
                        "sanity_max_turns": spec.sanity_max_turns, "sanity_max_actions": spec.sanity_max_actions},
            "required_output_coverage": coverage,
            "all_required_output_fields_covered": bool(coverage) and all(row["covered"] for row in coverage),
            "already_verified_facts": verified_facts,
            "repeated_read_target_failures": repeated_read_targets,
            "verified_absent_read_targets": verified_absent_targets,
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
        if self._last_finish_refusal_reason:
            ctx["finish_refusal_to_repair_exactly"] = self._last_finish_refusal_reason
        if site_inventory:
            # Keep the legacy inventory spelling for prompt compatibility while making the zero-network
            # Turn-1 preload explicit to planners and prompt-cache consumers.
            ctx["site_inventory"] = site_inventory
            ctx["preloaded_site_capabilities"] = site_inventory
        reusable_leaf_specs = self._reusable_partial_leaf_specs()
        if reusable_leaf_specs:
            ctx["reusable_verified_leaf_specs"] = reusable_leaf_specs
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

    def _execute_ready(self, ready: list[CompassAction], tracker: BudgetTracker) -> dict[str, StepSpec]:
        prepared: dict[str, StepSpec] = {}
        parallel: list[tuple[CompassAction, StepSpec]] = []
        parallel_targets: set[tuple[str, str, str]] = set()
        parallel_maps: list[tuple[CompassAction, dict[str, Any], float]] = []
        parallel_map_hosts: set[str] = set()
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
                target_key = ((host_key, _parallel_start_url_key(spec.start_url), "interactive")
                              if self._interactive_state is not None else _parallel_read_target_key(spec))
                if (spec.effect_class == "read_only" and not spec.session_id
                        and host_key and target_key not in parallel_targets):
                    parallel_targets.add(target_key)
                    parallel.append((action, spec))
                else:
                    sequential.append((action, spec))
            elif action.type == "ensure_map":
                try:
                    prepared_map = self._prepare_ensure_map_action(action)
                except (ResolutionError, ValueError, TypeError) as exc:
                    if self._consume_step(tracker):
                        self._record_diagnosed_failure(action, "failed", error=str(exc),
                                                       host=action.host or action.site)
                    else:
                        self._record_simple_trace(action, "skipped", error="planner action budget exhausted")
                    continue
                keyed_host = prepared_map["keyed_host"]
                if keyed_host not in parallel_map_hosts:
                    parallel_map_hosts.add(keyed_host)
                    if self._consume_step(tracker):
                        parallel_maps.append((action, prepared_map, time.perf_counter()))
                    else:
                        self._record_simple_trace(action, "skipped", error="planner action budget exhausted")
                else:
                    sequential.append(action)
            else:
                sequential.append(action)

        # Sequential actions include sessioned/mutating writes, exact duplicate read targets, and non-browser actions.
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

        self._run_parallel_ensure_maps(parallel_maps, tracker)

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
                    if action.type == "create_action" and not self._create_action_preexecute(action, spec):
                        continue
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
        if self._abstain_audit_active and self._abstain_audit_budget_error(tracker):
            return False
        tracker.count_step()
        return True

    # ------------------------------------------------------------------ individual actions

    def _registry_uses_verified_readonly_automap(self) -> bool:
        if not isinstance(self.registry, SiteRegistry) or getattr(self.registry, "mapper", None) is not None:
            return False
        ensure = getattr(self.registry, "ensure_map", None)
        implementation = getattr(ensure, "__func__", ensure)
        return implementation is _SITE_REGISTRY_ENSURE_MAP

    @staticmethod
    def _mapping_info_write_or_audit_unsafe(info: Any) -> bool:
        if not isinstance(info, dict):
            return True
        if any(bool(info.get(key)) for key in (
            "write_observed", "writes_observed", "mutation_observed", "mutating", "unsafe",
            "audit_incomplete", "unaudited",
        )):
            return True
        effect = str(info.get("effect_class") or "read_only").strip().casefold()
        if effect != "read_only":
            return True
        if info.get("side_effects"):
            return True
        evidence = info.get("evidence") if isinstance(info.get("evidence"), dict) else {}
        requests = info.get("requests") or evidence.get("requests") or []
        page_or_site = info.get("final_url") or info.get("site") or info.get("cache_key")
        return any(request_is_write_for_read_only(req, page_or_site) for req in requests)

    @staticmethod
    def _mapping_info_explicit_write_or_audit_unsafe(info: Any) -> bool:
        """Contradicting hard evidence that even a clean-readonly attestation cannot override."""
        if not isinstance(info, dict):
            return True
        if any(bool(info.get(key)) for key in (
            "write_observed", "writes_observed", "mutation_observed", "mutating", "unsafe",
            "audit_incomplete", "unaudited",
        )):
            return True
        effect = str(info.get("effect_class") or "read_only").strip().casefold()
        if effect != "read_only":
            return True
        evidence = info.get("evidence") if isinstance(info.get("evidence"), dict) else {}
        requests = info.get("requests") or evidence.get("requests") or []
        page_or_site = info.get("final_url") or info.get("site") or info.get("cache_key")
        return any(request_is_write_for_read_only(req, page_or_site) for req in requests)

    def _prepare_ensure_map_action(self, action: CompassAction) -> dict[str, Any]:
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
        return {
            "host": str(host),
            "keyed_host": auth.keyed(str(host), auth_state),
            "start_url": start_url,
            "auth_state": auth_state,
            "stale": bool(action.stale),
        }

    def _postprocess_ensure_map(self, action: CompassAction, prepared: dict[str, Any], tracker: BudgetTracker,
                                t0: float, ensure_result: tuple[Any, dict[str, Any], float, bool] | None = None,
                                worker_error: str | None = None, mapping_credit_s: float | None = None) -> None:
        host = prepared["host"]
        if worker_error is not None:
            self._record_diagnosed_failure(action, "failed", error=worker_error, latency=time.perf_counter() - t0,
                                           host=host)
            return
        m, info, mapping_duration_s, cache_or_reuse_hit = ensure_result
        if m and info.get("mapped") is True and not cache_or_reuse_hit:
            tracker.add_mapping_credit(mapping_duration_s if mapping_credit_s is None else mapping_credit_s)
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

    def _execute_ensure_map(self, action: CompassAction, prepared: dict[str, Any], tracker: BudgetTracker,
                            t0: float) -> None:
        ensure_result = self._call_with_deadline(
            lambda: self._ensure_map_with_tracking(prepared["keyed_host"], prepared["start_url"],
                                                   stale=prepared["stale"]),
            "ensure_map",
        )
        self._postprocess_ensure_map(action, prepared, tracker, t0, ensure_result)

    def _run_parallel_ensure_maps(self, items: list[tuple[CompassAction, dict[str, Any], float]],
                                  tracker: BudgetTracker) -> None:
        if not items:
            return
        if len(items) == 1:
            action, prepared, t0 = items[0]
            self._execute_ensure_map(action, prepared, tracker, t0)
            return
        futures: dict[Future, tuple[CompassAction, dict[str, Any], float]] = {}
        finished_at: dict[Future, float] = {}
        lock = threading.Lock()

        def note_finish(fut: Future) -> None:
            with lock:
                finished_at.setdefault(fut, tracker.clock())

        initial_wait_s = self._require_time("parallel ensure_map actions")
        wait_deadline = time.perf_counter() + initial_wait_s
        batch_start = tracker.clock()
        for action, prepared, t0 in items:
            fut = self._submit_tracked(
                lambda prepared=prepared: self._ensure_map_with_tracking(
                    prepared["keyed_host"], prepared["start_url"], stale=prepared["stale"]),
                f"ensure_map {action.id}",
                check_deadline=False,
            )
            futures[fut] = (action, prepared, t0)
            fut.add_done_callback(note_finish)
        pending = set(futures)
        while pending:
            remaining = max(0.0, wait_deadline - time.perf_counter())
            done, pending = wait(pending, timeout=remaining, return_when=FIRST_COMPLETED)
            if not done:
                raise DeadlineExceeded(f"{self._timeout_reason()} while waiting for parallel ensure_map actions")
        batch_end = tracker.clock()
        with lock:
            ordered = sorted(futures, key=lambda f: finished_at.get(f, batch_end))
        outcomes = []
        physical_duration = 0.0
        for fut in ordered:
            action, prepared, t0 = futures[fut]
            self._settle(fut)
            value, error, exc = self._future_outcome(fut)
            outcomes.append((fut, action, prepared, t0, value, error, exc))
            if error is None and isinstance(value, tuple) and len(value) == 4:
                m, info, duration, cache_hit = value
                if m and info.get("mapped") is True and not cache_hit:
                    physical_duration += max(0.0, float(duration or 0.0))
        wall_span = max(0.0, batch_end - batch_start)
        credit_scale = min(1.0, wall_span / physical_duration) if physical_duration > 0 else 1.0
        for _fut, action, prepared, t0, value, error, _exc in outcomes:
            credit = None
            if error is None and isinstance(value, tuple) and len(value) == 4:
                credit = max(0.0, float(value[2] or 0.0)) * credit_scale
            if error is not None:
                self._postprocess_ensure_map(action, prepared, tracker, t0, worker_error=error)
            else:
                self._postprocess_ensure_map(action, prepared, tracker, t0, value, mapping_credit_s=credit)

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
        verified_readonly_automap = self._registry_uses_verified_readonly_automap()
        readonly_audit_clean = isinstance(info, dict) and info.get("readonly_audit_clean") is True
        explicit_write_or_audit_issue = self._mapping_info_explicit_write_or_audit_unsafe(info)
        clean_physical_readonly_map = (
            verified_readonly_automap
            and readonly_audit_clean
            and not explicit_write_or_audit_issue
            and not self._mapping_info_write_or_audit_unsafe(info)
        )
        if not cache_hit and not clean_physical_readonly_map:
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
                prepared_map = self._prepare_ensure_map_action(action)
                self._execute_ensure_map(action, prepared_map, tracker, t0)
                return
            if action.type == "compute":
                try:
                    parsed_expression = parse_compute_expression(action.expression or "")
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
                _check_ranked_outputs_are_sorted(parsed_expression, value, self._goal_text)
                provenance, origin_shape = self._compute_provenance(action, inputs, output_value=value)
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
            current_contract_key = str(signature.get("contract_key") or "")
            if isinstance(action.raw, dict) and ("contract_key" in action.raw or self._replay_contract_validation):
                # During warm replay a missing pin is an empty legacy pin, not a wildcard: keyed
                # current contracts do not match it.  Cold planner actions carry no pin at all.
                pinned_contract_key = str(action.raw.get("contract_key") or "")
                if pinned_contract_key != current_contract_key:
                    raise ResolutionError(
                        f"call_action {wanted_id} contract changed: cached contract_key "
                        f"{pinned_contract_key!r} does not match current contract_key {current_contract_key!r}"
                    )
            self._call_action_contract_keys[action.id] = current_contract_key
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
            # contract.StepSpec has no declared fields for these yet; the leaf-side binding path reads
            # them duck-typed here, just as it does for max_external_operations.  Keep the exact
            # (shape key, canonical params, contract key) triple together so warm replay can reuse the
            # previously verified binding without paying verifier/model cost for already pinned inputs.
            spec.forced_params = copy.deepcopy(forced_params)
            spec.shape_id = shape_key
            spec.contract_key = current_contract_key
            return spec, None
        except (ResolutionError, ValueError, TypeError) as e:
            self._forced_action_shapes.pop(action.id, None)
            self._call_action_changed_params.pop(action.id, None)
            self._call_action_contract_keys.pop(action.id, None)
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
                original_goal=self._goal_text or None,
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
            indexed = store.indexed_task(store_key, spec.task, contract_key, start_url=spec.start_url or "")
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

    def _create_action_preexecute(self, action: CompassAction, spec: StepSpec) -> bool:
        """Snapshot pre-existing bindings and ensure the host map before any create-action leaf starts."""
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
            return False
        if not mapped:
            detail = (map_info or {}).get("external") or (map_info or {}).get("error") or "site could not be mapped"
            status = "external" if (map_info or {}).get("external") else "failed"
            self._record_diagnosed_failure(action, status, host=spec.site,
                                           error=f"ensure_map before create_action failed: {detail}",
                                           effect_class=spec.effect_class, task_kind=spec.task_kind)
            return False
        return True

    def _execute_prepared_run(self, action: CompassAction, spec: StepSpec, tracker: BudgetTracker) -> None:
        if not self._admit_run(action, spec, tracker):
            return
        if action.type == "create_action" and not self._create_action_preexecute(action, spec):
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

    @staticmethod
    def _bypasses_read_dedupe(action: CompassAction) -> bool:
        return action.type == "create_action" or (isinstance(action.raw, dict) and action.raw.get("fresh_read_replay") is True)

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

        read_key = self._read_dedupe_key(spec) if not self._bypasses_read_dedupe(action) else None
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

        ext_block_key = self._external_block_target_key(spec)
        if ext_block_key and ext_block_key in self._read_target_external_blocked_keys:
            self._record_simple_trace(
                action, "skipped", host=spec.site,
                error=("external block already stopped this read-only target on this page; do not retry or rephrase it, "
                       "report the human/external access requirement instead"),
            )
            return False
        target_key = self._read_target_key(spec)
        if target_key and (target_key in self._read_target_absent_keys
                           or self._read_target_failure_counts.get(target_key, 0) >= 2):
            absent = target_key in self._read_target_absent_keys
            self._record_simple_trace(
                action, "skipped", host=spec.site,
                error=("verified absence already answers this read-only target on this page; use the empty rows/compute "
                       "evidence or abstain instead of rephrasing it" if absent else
                       "same read-only target already failed or abstained twice on this page; "
                       "use verified rows/absence evidence or a different evidence path instead of rephrasing it"),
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
        raw_text = getattr(receipt, "_raw_final_text", None)
        if isinstance(raw_text, str) and raw_text:
            self._raw_final_texts[id(public)] = raw_text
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
        status = ("ok" if receipt.ok else
                  "external" if receipt.status == "external" else
                  "abstained" if receipt.status == "abstained" else "failed")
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
                indexed = store.indexed_task(store_key, spec.task, contract_key, start_url=spec.start_url or "")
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
        target_key = self._read_target_key(spec)
        ext_block_key = self._external_block_target_key(spec)
        if (target_key and receipt.verified
                and self._verified_absence_output(receipt.output, receipt.status, receipt.evidence)):
            self._read_target_absent_keys.add(target_key)
        if ext_block_key and status == "external":
            self._read_target_external_blocked_keys.add(ext_block_key)
            final_url = (receipt.final_url or "").strip()
            if final_url and final_url != (spec.start_url or "").strip():
                dest_site = normalize_host(final_url) or receipt.site or spec.site or ""
                dest_parsed = urlparse(final_url)
                dest_url = (final_url.rstrip("/")
                            if (dest_parsed.path or "").strip("/") and not dest_parsed.query and not dest_parsed.fragment
                            else final_url)
                self._read_target_external_blocked_keys.add(
                    _canonical_json([dest_site, dest_url, spec.task_kind, ["url"], spec.auth_state or None])
                )
        if target_key and status in {"failed", "abstained"}:
            self._read_target_failure_counts[target_key] = self._read_target_failure_counts.get(target_key, 0) + 1
        self._record_value_trace(action, status=status, output=leaf_output, host=receipt.site or spec.site,
                                 error=error, latency=latency, receipt=public, grounded=grounded,
                                 llm_calls=float(receipt.llm_calls or 0.0), usd=float(receipt.usd or 0.0),
                                 diagnostic=diagnostic_payload)
        if create_metadata is not None and action.id in self.values:
            # Action ids/signatures are audit metadata, not answer evidence, and deliberately live at
            # @<create>.action rather than anywhere under @<create>.output.
            self.values[action.id]["action"] = create_metadata

        read_key = self._read_dedupe_key(spec) if not self._bypasses_read_dedupe(action) else None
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
        """Hosts navigated to or linked verbatim in a verified receipt become readable (never writable) in this run."""
        if public.get("ok") is not True or public.get("verified") is not True:
            return
        urls: list[str] = [u for u in list(public.get("visited_urls") or []) + [public.get("final_url")]
                           if isinstance(u, str) and u]
        # Verified receipt outputs (e.g. a registration document naming an external Unicode mapping URL)
        # were already grounded verbatim on the verified page, so their http(s) hosts are readable.
        url_re = re.compile(r"https?://[^\s<>'\"`)\]]+", re.I)

        def collect_urls(val: Any) -> None:
            if len(urls) >= 200:
                return
            if isinstance(val, str):
                for m in url_re.finditer(val):
                    if len(urls) >= 200:
                        break
                    urls.append(m.group(0).rstrip(".,;:"))
            elif isinstance(val, dict):
                for child in val.values():
                    collect_urls(child)
            elif isinstance(val, (list, tuple)):
                for child in val:
                    collect_urls(child)

        collect_urls(public.get("output"))
        for url in urls:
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

    @staticmethod
    def _task_navigates_to_other_page(task_text: str) -> bool:
        return bool(re.search(
            r"\b(?:follow|open|go\s+to|navigate\s+to|visit|click)\b.{0,80}"
            r"\b(?:link|page|section|tab|docs?|documentation|manual|pricing|about|releases?|archive)\b",
            task_text or "",
            re.I,
        ))

    def _read_target_key(self, spec: StepSpec) -> str | None:
        if spec.effect_class != "read_only" or spec.session_id or spec.task_kind == "mutate":
            return None
        targets: set[str] = set()
        for target in _extract_versioned_target_specs(spec.task or ""):
            targets.add(str(target["key"]))
        for _delimiter, quoted in re.findall(r"(['\"])(.*?)\1", spec.task or ""):
            normalized = _normalized_alnum_phrase(quoted)
            # Quoted non-version labels are still exact item identities. A bare number, however,
            # is only evidence when attached to an entity by the versioned extraction above.
            if len(normalized) >= 3 and not re.fullmatch(r"v?(?:\d+(?:-\d+)*)", normalized):
                targets.add(normalized)
        # Distinct hex/codepoint/numeric interval slices on the same large document (e.g. A720-A76F vs A770-A7BF)
        # are distinct read targets and must not collide in failure tracking.
        for lo, hi in re.findall(r"\b(?:0x)?([0-9A-Fa-f]{3,6})\s*(?:-|\u2013|\u2014|\.\.)\s*(?:0x)?([0-9A-Fa-f]{3,6})\b",
                                 spec.task or ""):
            targets.add(f"range:{lo.lower()}-{hi.lower()}")
        site = spec.site or normalize_host(spec.start_url) or ""
        start_url = (spec.start_url or "").strip()
        if not targets:
            if not start_url or self._task_navigates_to_other_page(spec.task or ""):
                return None
            parsed = urlparse(start_url)
            has_subpath = bool((parsed.path or "").strip("/")) or bool(parsed.query) or bool(parsed.fragment)
            if not has_subpath:
                return None
            canonical_url = start_url.rstrip("/") if not parsed.query and not parsed.fragment else start_url
            # A read of a different set of fields on the same page is a different target (v6 S4: runway rows
            # verified, then smaller airport-fact reads were hard-stopped by the earlier full-page failures).
            schema = spec.output_schema if isinstance(spec.output_schema, dict) else {}
            props = schema.get("properties") if isinstance(schema.get("properties"), dict) else schema
            fields = sorted(str(k) for k in props if k not in {"type", "required", "items", "additionalProperties"})
            return _canonical_json([site, canonical_url, spec.task_kind, ["url", *fields], spec.auth_state or None])
        return _canonical_json([
            site,
            start_url,
            spec.task_kind,
            sorted(targets),
            spec.auth_state or None,
        ])

    def _external_block_target_key(self, spec: StepSpec) -> str | None:
        """Stable hard-stop key for an externally blocked read-only step.

        - Versioned/quoted targets key on the extracted target identities.
        - Navigation tasks that follow a link/subpage from a shared starting page (whether ``/`` or
          ``/docs``) key on the full SHA-256 of the normalized task (no prefix truncation), while
          the blocked ``final_url`` is also recorded separately so direct reads of the blocked
          destination hard-stop immediately.
        - Direct unquoted reads of ``start_url`` key on ``(site, canonical_url, task_kind, ["url"])``
          so rephrasing a blocked page read hard-stops immediately.
        """
        if spec.effect_class != "read_only" or spec.session_id or spec.task_kind == "mutate":
            return None
        target_key = self._read_target_key(spec)
        if target_key is not None:
            return target_key
        site = spec.site or normalize_host(spec.start_url) or ""
        start_url = (spec.start_url or "").strip()
        if not start_url:
            return None
        parsed = urlparse(start_url)
        has_subpath = bool((parsed.path or "").strip("/")) or bool(parsed.query) or bool(parsed.fragment)
        canonical_url = (start_url.rstrip("/")
                         if has_subpath and not parsed.query and not parsed.fragment
                         else start_url)
        task_text = spec.task or ""
        if self._task_navigates_to_other_page(task_text):
            normalized = _normalized_alnum_phrase(task_text)
            digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
            return _canonical_json([site, canonical_url, spec.task_kind, [f"nav:{digest}"], spec.auth_state or None])
        return _canonical_json([site, canonical_url, spec.task_kind, ["url"], spec.auth_state or None])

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
        raw_obs_text = getattr(obs_receipt, "_raw_final_text", None)
        if isinstance(raw_obs_text, str) and raw_obs_text:
            self._raw_final_texts[id(public)] = raw_obs_text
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

    # ------------------------------------------------------------------ abstain audit

    def _abstain_audit_budget_error(self, tracker: BudgetTracker) -> str | None:
        if not self._abstain_audit_active:
            return None
        if time.monotonic() >= self._abstain_audit_deadline_monotonic:
            return "abstain audit time budget exhausted"
        if tracker.steps - self._abstain_audit_action_start >= _ABSTAIN_AUDIT_MAX_ACTIONS:
            return "abstain audit action budget exhausted"
        return None

    def _abstain_audit_prompt(self, spec: GoalSpec, reason: str | None) -> str:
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
                "output": _shrink(rec.get("output"), max_items=10, max_chars=420),
            })

        failed_actions = []
        observations = []
        for trace in self.traces[-30:]:
            if isinstance(trace.action, dict) and trace.action.get("replay_discarded"):
                continue
            row = {
                "id": trace.action_id,
                "type": trace.action_type,
                "status": trace.status,
                "host": trace.host,
                "error": _clip_text(trace.error, 1000),
                "output": _shrink(trace.output, max_items=6, max_chars=240),
            }
            observations.append(row)
            if trace.status != "ok" and len(failed_actions) < 12:
                failed_actions.append({
                    "id": trace.action_id,
                    "type": trace.action_type,
                    "status": trace.status,
                    "error": _clip_text(trace.error, 1000),
                    "action": _shrink(trace.action, max_items=10, max_chars=360),
                })

        ctx = {
            "goal": spec.goal,
            "terminal_abstain_reason_exact": reason or "",
            "last_finish_refusal_exact": self._last_finish_refusal_reason or "",
            "required_output_coverage": self._required_output_coverage(),
            "already_verified_facts": verified_facts,
            "failed_actions_and_errors": failed_actions,
            "observations_newest_last": observations,
            "available_finish_refs": self._available_finish_refs(),
            "blocked_hosts": self._blocked_hosts_bounded(),
            "abstain_audit_budget": {
                "max_actions": _ABSTAIN_AUDIT_MAX_ACTIONS,
                "max_followup_planner_turns": _ABSTAIN_AUDIT_MAX_FOLLOWUP_TURNS,
                "max_time_s": _ABSTAIN_AUDIT_MAX_TIME_S,
            },
        }
        return self._serialize_planner_context(ctx)

    def _call_abstain_auditor(self, spec: GoalSpec, reason: str | None, timeout_s: float) -> Any:
        prompt = self._abstain_audit_prompt(spec, reason)
        call_kwargs = {}
        if _callable_accepts_kwarg(self.complete, "max_attempts"):
            call_kwargs["max_attempts"] = 1
        try:
            response = self.complete(self._planner_model_for_call(), _ABSTAIN_AUDIT_SYSTEM, prompt,
                                     json_schema=None, timeout_s=timeout_s, **call_kwargs)
        except Exception as e:
            sent = self._planner_exception_attempts(e)
            self.planner_calls += sent
            self._planner_attempts += sent
            self.planner_usd += float(getattr(e, "usd_settled", 0.0) or 0.0)
            self.planner_usd_held += float(getattr(e, "usd_reserved", 0.0) or 0.0)
            raise
        text, obj, meta = _response_parts(response)
        try:
            successful_attempts = max(1, int(meta.get("attempts") or 1))
        except (TypeError, ValueError):
            successful_attempts = 1
        self.planner_calls += successful_attempts
        self._planner_attempts += successful_attempts
        try:
            if meta.get("usd") is None:
                self.usd_unknown_calls += 1
            self.planner_usd += float(meta.get("usd") or 0.0)
            self.planner_usd_held += float(meta.get("usd_held") or 0.0)
            self.planner_latency_s += float(meta.get("latency_s") or 0.0)
        except (TypeError, ValueError):
            pass
        if meta:
            audit_meta = dict(meta)
            audit_meta["abstain_audit"] = True
            self.provider_responses.append(audit_meta)
        if obj is None:
            raise PlannerError(f"abstain auditor returned no JSON object: {text[:240]!r}")
        return obj

    def _parse_abstain_audit_alternative(self, obj: Any) -> tuple[bool, list[CompassAction], str]:
        if not isinstance(obj, dict):
            raise ValueError("auditor response must be a JSON object")
        decision = str(obj.get("decision") or "").strip().upper()
        reason = str(obj.get("reason") or "")[:500]
        if decision == "CERTIFY_ABSTAIN":
            return True, [], reason
        if decision != "TRY_ALTERNATIVE":
            raise ValueError("auditor decision must be CERTIFY_ABSTAIN or TRY_ALTERNATIVE")
        raw_actions = obj.get("actions")
        if not isinstance(raw_actions, list) or not raw_actions:
            raise ValueError("TRY_ALTERNATIVE requires a non-empty actions list")
        if len(raw_actions) > _ABSTAIN_AUDIT_MAX_ACTIONS:
            raise ValueError(f"alternative exceeds audit action budget ({len(raw_actions)}/{_ABSTAIN_AUDIT_MAX_ACTIONS})")
        actions: list[CompassAction] = []
        for raw in raw_actions:
            if not isinstance(raw, dict):
                raise ValueError("alternative actions must be objects")
            action = self._validated_incoming_action(raw, batch_actions=actions)
            if action.type in {"abstain", "request_approval"}:
                raise ValueError("alternative may not emit abstain or request_approval")
            actions.append(action)
        work_actions = [action for action in actions if action.type not in TERMINAL_ACTIONS]
        if len(work_actions) > _ABSTAIN_AUDIT_MAX_ACTIONS:
            raise ValueError(f"alternative exceeds audit action budget ({len(work_actions)}/{_ABSTAIN_AUDIT_MAX_ACTIONS})")
        if work_actions and all(self._action_failure_counts.get(self._action_fingerprint(action), 0) > 0
                                for action in work_actions):
            raise ValueError("alternative repeats only action shapes that already failed")
        return False, actions, reason

    def _run_abstain_audit(self, reason: str | None) -> CompassResult | None:
        """Run the one-shot abstain audit and any bounded verified alternative.

        ``None`` means the original abstain should be accepted (certified, unauditable, or the
        alternative did not verify).  A returned CompassResult is already terminal and replaces it.
        """
        if self._abstain_audit_active or self._abstain_audit_attempts >= self._max_abstain_audits:
            return None
        spec = self._current_goal_spec
        tracker = self._budget_tracker
        if spec is None or tracker is None:
            return None
        try:
            run_remaining = tracker.remaining_s()
        except Exception:  # noqa: BLE001 - a fake clock in tests may not implement the full tracker API
            run_remaining = 0.0
        if run_remaining <= 2.0:
            return None
        if self._blocked_hosts:
            # A diagnosed external block (bot challenge, 403, out-of-scope redirect) already explains the
            # abstain; in the recorded runs every such audit could only certify, so skip the model call.
            return None

        self._abstain_audit_attempts += 1
        started_mono = time.monotonic()
        self._abstain_audit_started_monotonic = started_mono
        self._abstain_audit_deadline_monotonic = started_mono + min(_ABSTAIN_AUDIT_MAX_TIME_S, run_remaining)
        self._abstain_audit_action_start = tracker.steps
        self._abstain_audit_followup_turns = 0
        audit_meta: dict[str, Any] = {
            "attempts": int(self._abstain_audit_attempts),
            "max_attempts": int(self._max_abstain_audits),
            "trigger_reason": _clip_text(reason, 1000),
            "certified": False,
            "alternative_action_ids": [],
            "followup_planner_turns": 0,
            "max_actions": _ABSTAIN_AUDIT_MAX_ACTIONS,
            "max_followup_planner_turns": _ABSTAIN_AUDIT_MAX_FOLLOWUP_TURNS,
            "max_time_s": _ABSTAIN_AUDIT_MAX_TIME_S,
        }
        self._abstain_audit_metadata = audit_meta
        self._abstain_audit_active = True
        terminal_result: CompassResult | None = None
        try:
            timeout_s = max(0.001, min(self.planner_timeout_s, run_remaining,
                                       self._abstain_audit_deadline_monotonic - started_mono))
            try:
                obj = self._call_abstain_auditor(spec, reason, timeout_s)
            except Exception as e:  # noqa: BLE001 - audit is best-effort; never turn the original abstain into a crash
                audit_meta["outcome"] = "auditor_call_failed"
                audit_meta["error"] = f"{type(e).__name__}: {str(e)[:300]}"
                self.errors.append("abstain auditor call failed: " + audit_meta["error"])
                return None

            try:
                certified, alternative, alternative_reason = self._parse_abstain_audit_alternative(obj)
            except (ValueError, TypeError) as e:
                audit_meta["outcome"] = "invalid_alternative"
                audit_meta["error"] = str(e)[:500]
                return None
            audit_meta["auditor_reason"] = alternative_reason
            if certified:
                audit_meta["outcome"] = "certified"
                audit_meta["certified"] = True
                return None

            audit_meta["alternative_action_ids"] = [action.id for action in alternative]
            terminal = self._execute_batch(alternative, tracker)
            if terminal is not None:
                terminal_result = terminal
                audit_meta["outcome"] = ("alternative_completed" if terminal.status == "completed"
                                         else f"terminal_{terminal.status}")
                return terminal

            while self._abstain_audit_followup_turns < _ABSTAIN_AUDIT_MAX_FOLLOWUP_TURNS:
                budget_error = self._abstain_audit_budget_error(tracker)
                if budget_error:
                    audit_meta["budget_stop"] = budget_error
                    break
                self._abstain_audit_followup_turns += 1
                audit_meta["followup_planner_turns"] = int(self._abstain_audit_followup_turns)
                followup_actions = self._plan(spec)
                repeated = self._repeated_failed_action(followup_actions)
                if repeated is not None:
                    audit_meta["budget_stop"] = "followup repeated an action that already failed twice"
                    break
                terminal = self._execute_batch(followup_actions, tracker)
                if terminal is not None:
                    terminal_result = terminal
                    audit_meta["outcome"] = ("alternative_completed" if terminal.status == "completed"
                                             else f"terminal_{terminal.status}")
                    return terminal

            budget_error = self._abstain_audit_budget_error(tracker)
            if budget_error:
                audit_meta["budget_stop"] = budget_error
                audit_meta["outcome"] = "budget_exhausted"
            else:
                audit_meta["outcome"] = "alternative_incomplete"
            return None
        except DeadlineExceeded:
            raise
        except Exception as e:  # noqa: BLE001 - audit failure must not weaken or crash the original terminal path
            audit_meta["outcome"] = "auditor_execution_error"
            audit_meta["error"] = f"{type(e).__name__}: {str(e)[:300]}"
            self.errors.append("abstain auditor execution failed: " + audit_meta["error"])
            return None
        finally:
            self._abstain_audit_active = False
            audit_meta["elapsed_s"] = round(max(0.0, time.monotonic() - started_mono), 3)
            audit_meta["followup_planner_turns"] = int(self._abstain_audit_followup_turns)
            if terminal_result is not None:
                terminal_result.metadata["abstain_audit"] = copy.deepcopy(audit_meta)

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
        audited = self._run_abstain_audit(reason)
        if audited is not None:
            audited.latency_s = time.perf_counter() - started
            return audited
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
        if allow_repair:
            audited = self._run_abstain_audit(reason)
            if audited is not None:
                return audited
        return self._make_result(status="abstained", result=None, reason=reason)

    @staticmethod
    def _membership_lemma(word: str) -> str:
        word = word.casefold()
        if len(word) > 4 and word.endswith("ies"):
            return word[:-3] + "y"
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            return word[:-1]
        return word

    def _goal_inclusion_category_words(self) -> set[str]:
        """High-precision category nouns mentioned positively in the goal.

        This is not a general NLU pass.  It deliberately extracts only simple lowercase tokens
        so it can make a deterministic wrong-category check for rows that explicitly identify
        their own kind (for example ``Runway 10L/28R`` versus ``Helipad H1``).
        """
        out: set[str] = set()
        stop = {
            "the", "and", "for", "all", "each", "every", "count", "counts", "length", "lengths",
            "total", "totals", "information", "subsection", "subsections", "airport", "airports",
            "what", "which", "with", "from", "into", "using", "report", "answer", "record", "records",
        }
        goal = self._goal_text or ""
        for match in re.finditer(r"\b[A-Za-z][A-Za-z-]{2,}\b", goal):
            word = self._membership_lemma(match.group(0))
            if word in stop:
                continue
            prefix = goal[max(0, match.start() - 100):match.start()].casefold()
            excluded = re.search(
                r"(?:exclude|excluding|except(?:\s+for)?|other\s+than|not\s+including|ignore|omit)\W[^.;\n]{0,80}$",
                prefix,
            ) is not None
            if not excluded:
                out.add(word)
        return out

    def _explicit_row_kind(self, row: Any) -> str | None:
        if not isinstance(row, dict):
            return None
        generic = {"information", "section", "details", "detail", "item", "row", "record", "type", "name", "code"}
        for field in ("heading", "designator", "name", "title", "label", "category", "kind"):
            value = row.get(field)
            if not isinstance(value, str) or len(value) > 120:
                continue
            tokens = value.split()
            if not (2 <= len(tokens) <= 5):
                continue
            identifier_index = None
            for index, token in enumerate(tokens):
                stripped = token.strip("()[]{}#")
                if any(ch.isdigit() for ch in stripped) or "/" in stripped:
                    identifier_index = index
                    break
            if identifier_index is None:
                continue
            candidates: list[str] = []
            for index in range(identifier_index - 1, -1, -1):
                token = tokens[index].strip("()[]{}#,:;").casefold()
                if token.isalpha() and len(token) > 2:
                    candidates.append(token)
                    break
            if not candidates:
                for index in range(identifier_index + 1, len(tokens)):
                    token = tokens[index].strip("()[]{}#,:;").casefold()
                    if token.isalpha() and len(token) > 2:
                        candidates.append(token)
                        break
            if candidates:
                kind = self._membership_lemma(candidates[0])
                if kind not in generic:
                    return kind
        return None

    def _leaf_output_for_root(self, root: str) -> Any:
        for trace in reversed(self.traces):
            if trace.action_id == root and isinstance(trace.receipt, dict):
                return trace.receipt.get("output")
        return None

    def _origin_row_reference(self, path: str) -> tuple[str, str, int, list[Any], Any] | None:
        parts = str(path or "").split(".")
        if len(parts) < 2:
            return None
        root = parts[0]
        current = self._leaf_output_for_root(root)
        prefix = root
        for part in parts[1:]:
            if isinstance(current, (list, tuple)) and part.isdigit():
                index = int(part)
                if index < 0 or index >= len(current):
                    return None
                return root, prefix, index, list(current), current[index]
            if isinstance(current, dict) and part in current:
                current = current[part]
                prefix += "." + part
                continue
            return None
        return None

    def _wrong_category_row_paths(self, origin_paths: set[str]) -> list[str]:
        """Explicit wrong-category rows among referenced collection members.

        The check fires only when the collection itself contains at least one explicit member of
        a category positively named by the goal.  Rows with no explicit kind are ignored: many
        correct tables use bare designators, and the LLM verifier remains responsible there.
        """
        inclusion = self._goal_inclusion_category_words()
        if not inclusion or not origin_paths:
            return []
        refs: dict[tuple[str, str], tuple[list[Any], set[int]]] = {}
        for raw_path in list(origin_paths)[:20000]:
            if not isinstance(raw_path, str):
                continue
            ref = self._origin_row_reference(self._canonical_origin_path(raw_path))
            if ref is None:
                continue
            root, prefix, index, rows, _row = ref
            key = (root, prefix)
            if key not in refs:
                refs[key] = (rows, set())
            refs[key][1].add(index)
        bad: set[str] = set()
        for (root, prefix), (rows, referenced_indexes) in refs.items():
            kinds = {index: self._explicit_row_kind(row) for index, row in enumerate(rows) if isinstance(row, dict)}
            explicit_kinds = {kind for kind in kinds.values() if kind}
            if not explicit_kinds or not (explicit_kinds & inclusion):
                continue
            for index, kind in kinds.items():
                if kind and kind not in inclusion and index in referenced_indexes:
                    bad.add(f"{prefix}.{index}")
        return sorted(bad)

    def _finish_membership_violation(self, value: Any) -> list[str]:
        refs: set[str] = set()

        def walk(node: Any, depth: int = 0) -> None:
            if depth > 12 or len(refs) > 20000:
                return
            if isinstance(node, dict):
                if set(node) == {"$ref"} and isinstance(node.get("$ref"), str):
                    paths = self._reference_origin_paths(node["$ref"]) or set()
                    refs.update(self._canonical_origin_path(path) for path in paths)
                    return
                for child in node.values():
                    walk(child, depth + 1)
            elif isinstance(node, list):
                for child in node:
                    walk(child, depth + 1)
            elif isinstance(node, str) and node.strip().startswith("@"):
                paths = self._reference_origin_paths(node) or set()
                refs.update(self._canonical_origin_path(path) for path in paths)

        walk(value)
        return self._wrong_category_row_paths(refs)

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
            reason_text = reason.casefold()
            wants_not_found = (
                bool(re.search(
                    r"\b(?:not\s+found|no\s+such|does\s+not\s+exist|do\s+not\s+exist|"
                    r"neither|absent|missing|not\s+listed|not\s+present)\b",
                    reason_text,
                ))
                or self._contains_false_flag(
                    result,
                    explicit_absence_answer=self._explicit_absence_answer_context(reason),
                )
            )
            def absence_null_pair(raw_node: Any, resolved_node: Any) -> bool:
                if not isinstance(raw_node, dict) or not isinstance(resolved_node, dict):
                    return False
                has_null_reference = any(
                    resolved_node.get(key) is None and self._reference_token(raw_child) is not None
                    for key, raw_child in raw_node.items()
                )
                has_false = any(
                    resolved_node.get(key) is False and self._false_flag_key(str(key))
                    for key in raw_node
                )
                return (has_null_reference and has_false) or any(
                    absence_null_pair(raw_child, resolved_node.get(key))
                    for key, raw_child in raw_node.items()
                )

            if (withhold_reason is None and wants_not_found and absence_null_pair(action.result, result)
                    and not self._target_specific_absence_evidence(absence_sources)):
                withhold_reason = "abstain result withheld: not_found requires verified target-specific absence evidence"
            if withhold_reason is None and result is not None:
                absence_null_paths = self._validated_absence_null_paths(action.result, result, absence_sources)
                provenance, bad_paths = self._provenance_detail(
                    action.result, finish_sources=absence_sources, absence_null_paths=absence_null_paths)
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
                combined_reason = reason or withhold_reason
                if reason and withhold_reason.casefold() not in reason.casefold():
                    combined_reason = f"{reason} ({withhold_reason})"
                audited = self._run_abstain_audit(combined_reason)
                if audited is not None:
                    return audited
                return self._make_result(
                    status="abstained",
                    result=None,
                    reason=combined_reason,
                    metadata={"payload_withheld_reason": withhold_reason},
                )
            status = "not_found" if wants_not_found else "abstained"
            if status == "abstained":
                audited = self._run_abstain_audit(reason)
                if audited is not None:
                    return audited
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
        if result is None or (isinstance(result, (dict, list, str)) and len(result) == 0):
            reason = (
                "finish refused: resolved result is empty or null; "
                "ensure every referenced step/compute output is non-null before calling finish"
            )
            return self._finish_refusal(action, reason, "empty_result", has_ok_leaf=bool(ok_leaf),
                                        allow_repair=allow_finish_repair)
        if not ok_leaf:
            reason = "finish refused: no successful verified leaf receipt grounds the answer"
            return self._finish_refusal(action, reason, "no_ok_leaf", has_ok_leaf=False,
                                        allow_repair=allow_finish_repair)
        finish_source_ids = set(action.sources)
        absence_note_paths = self._verified_absence_note_paths(action.result, result, finish_source_ids)
        absence_null_paths = self._validated_absence_null_paths(action.result, result, finish_source_ids)
        provenance, bad_paths = self._provenance_detail(
            action.result,
            finish_sources=finish_source_ids,
            absence_note_paths=absence_note_paths,
            absence_null_paths=absence_null_paths,
        )
        if provenance != "grounded":
            detail = ", ".join(bad_paths[:6]) or "$"
            reason = ("finish refused: final result contains literal or ungrounded values at " + detail +
                      "; use references to verified leaf output or grounded compute results "
                      "(for composite/interval labels like 'a_to_b', build them in compute with an f-string citing grounded values)")
            return self._finish_refusal(action, reason, "ungrounded_literal", bad_paths=bad_paths,
                                        has_ok_leaf=bool(ok_leaf), allow_repair=allow_finish_repair)
        membership_bad = self._finish_membership_violation(action.result)
        if membership_bad:
            bad_text = ", ".join(membership_bad[:4])
            reason = (
                "finish refused: final result depends on wrong-category collection row(s) "
                f"({bad_text}); filter collection rows to the category named by the original goal "
                "in a compute step before aggregating or finishing"
            )
            return self._finish_refusal(
                action, reason, "membership_mismatch",
                bad_paths=membership_bad,
                has_ok_leaf=bool(ok_leaf),
                allow_repair=allow_finish_repair,
            )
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
        explicit_absence_answer = self._explicit_absence_answer_context(action.reason)
        if self._contains_false_flag(result, explicit_absence_answer=explicit_absence_answer):
            finish_sources = set(action.sources)
            has_absence = (
                self._target_specific_absence_evidence(finish_sources)
                if self._finish_target_specs()
                else self._untargeted_absence_evidence(finish_sources)
            )
            if not has_absence:
                reason = "finish refused: not_found requires verified target-specific absence evidence"
                return self._finish_refusal(action, reason, "ungrounded_literal",
                                            has_ok_leaf=bool(ok_leaf), allow_repair=allow_finish_repair)
        self._attach_final_answer_source_lines(action, result)
        self._record_value_trace(action, status="ok", output=result, grounded=True)
        return self._make_result(status="completed", result=_jsonable(result), reason=action.reason)

    @staticmethod
    def _final_result_string_scalars(value: Any, *, limit: int = 32) -> list[str]:
        out: list[str] = []

        def walk(node: Any) -> None:
            if len(out) >= limit:
                return
            if isinstance(node, dict):
                for child in node.values():
                    walk(child)
            elif isinstance(node, (list, tuple)):
                for child in node:
                    walk(child)
            elif isinstance(node, str):
                text = node.strip()
                if text and len(text) <= 200 and text not in out:
                    out.append(text)

        walk(value)
        return out[:limit]

    @staticmethod
    def _verbatim_source_window(final_text: str, needle: str, *, width: int = 240) -> str | None:
        """One compact verbatim line/window from captured page text containing ``needle``."""
        if not final_text or not needle:
            return None
        for line in final_text.splitlines():
            pos = line.find(needle)
            if pos < 0:
                continue
            raw_line = line.strip()
            if len(raw_line) <= width:
                return raw_line
            # Long table rows are still verbatim text: choose the smallest contiguous window that
            # contains the answer token verbatim without collapsing internal spaces.
            offset = max(0, pos - max(0, (width - len(needle)) // 2))
            window = line[offset:offset + width]
            if needle not in window:
                window = line[pos:pos + width]
            return window.strip()[:width]
        pos = final_text.find(needle)
        if pos < 0:
            return None
        offset = max(0, pos - max(0, (width - len(needle)) // 2))
        window = final_text[offset:offset + width]
        if needle not in window:
            window = final_text[pos:pos + width]
        return window.strip()[:width]

    def _attach_final_answer_source_lines(self, action: CompassAction, result: Any) -> None:
        """Expose verbatim source lines for final scalars hidden by page-text truncation.

        Only harness-captured leaf ``final_text`` is consulted. The attachment is a bounded tail of
        at most sixteen lines and four kilobytes; existing excerpt content is never rewritten.
        """
        scalars = self._final_result_string_scalars(result)
        if not scalars:
            return
        for _leaf_action, receipt in self._cited_leaf_evidence(set(action.sources)):
            raw_contract = receipt.get("raw_contract") if isinstance(receipt.get("raw_contract"), dict) else {}
            final_text = (self._raw_final_texts.get(id(receipt))
                          or receipt.get("_raw_final_text") or receipt.get("final_text")
                          or raw_contract.get("_raw_final_text") or raw_contract.get("final_text"))
            if not isinstance(final_text, str) or not final_text:
                continue
            exported = str(receipt.get("page_text_excerpt") or receipt.get("page_excerpt") or "")
            additions: list[str] = []
            addition_chars = 0
            for scalar in scalars:
                if len(additions) >= 16 or addition_chars >= 4096 or scalar in exported:
                    continue
                line = self._verbatim_source_window(final_text, scalar)
                if not line or line in exported or line in additions:
                    continue
                if addition_chars + len(line) + 1 > 4096:
                    continue
                additions.append(line)
                addition_chars += len(line) + 1
            if not additions:
                continue
            cap = 48000

            def append_bounded(base_text: str) -> str:
                extra_lines = list(additions)
                tail = "\n...\n" + "\n".join(extra_lines)
                if len(base_text) + len(tail) <= cap:
                    return base_text + tail
                # Loop rescue to a fixed point so shrinking head_budget never evicts an earlier scalar.
                while True:
                    head_budget = max(0, cap - len(tail))
                    prefix = base_text[:head_budget]
                    changed = False
                    for scalar in scalars:
                        if scalar in prefix or scalar in tail or scalar not in base_text:
                            continue
                        rescue = self._verbatim_source_window(base_text, scalar)
                        if rescue and rescue not in extra_lines:
                            candidate = "\n...\n" + "\n".join([*extra_lines, rescue])
                            if len(candidate) <= cap:
                                extra_lines.append(rescue)
                                tail = candidate
                                changed = True
                                break
                    if not changed:
                        break
                return base_text[:max(0, cap - len(tail))] + tail

            for key in ("page_text_excerpt", "page_excerpt"):
                base = str(receipt.get(key) or "")
                receipt[key] = append_bounded(base)
            evidence = receipt.get("evidence")
            if isinstance(evidence, dict):
                base = str(evidence.get("page_excerpt") or "")
                evidence["page_excerpt"] = append_bounded(base)
            if isinstance(raw_contract, dict):
                raw_evidence = raw_contract.get("evidence")
                if isinstance(raw_evidence, dict):
                    base = str(raw_evidence.get("page_excerpt") or "")
                    raw_evidence["page_excerpt"] = append_bounded(base)

    # ------------------------------------------------------------------ provenance

    def _reference_provenance_shape(self, token: str) -> Any:
        parts = token.strip().lstrip("@").split(".")
        if not parts or not parts[0]:
            return None
        rec = self.values.get(parts[0])
        if rec is None or rec.get("status") != "ok" or "provenance" not in rec:
            return None
        output = rec.get("output")
        path = parts[1:]
        if path and path[0] in ("output", "result", "value"):
            path = path[1:]
        elif path and not ((isinstance(output, dict) and path[0] in output)
                           or (isinstance(output, (list, tuple)) and path[0].isdigit())):
            return None
        return _shape_at(rec["provenance"], path)

    def _reference_is_absence_null(self, token: str) -> bool:
        return self._reference_provenance_shape(token) == "absence_null"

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
            return _shape_grounded(self._reference_provenance_shape(token))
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
        return bool(tokens & {"available", "exists", "found", "listed", "present"})

    def _explicit_absence_answer_context(self, extra_text: Any = "") -> bool:
        text = f"{self._goal_text or ''} {extra_text or ''}".casefold()
        patterns = (
            r"\bexists?\b",
            r"\b(?:is|are|was|were|be|being|been)\s+(?:still\s+)?(?:available|listed|present)\b",
            r"\b(?:whether|if)\s+(?:it\s+)?(?:is\s+|are\s+|was\s+|were\s+)?(?:available|found|listed|present)\b",
            r"\b(?:absent|missing|not\s+found|not\s+listed|not\s+present|unavailable)\b",
        )
        return any(re.search(pattern, text) for pattern in patterns)

    def _contains_false_flag(self, value: Any, path: str = "$", *,
                             explicit_absence_answer: bool = False) -> bool:
        if value is False and (self._false_flag_key(path) or explicit_absence_answer):
            return True
        if isinstance(value, dict):
            return any(
                self._contains_false_flag(child, f"{path}.{key}", explicit_absence_answer=explicit_absence_answer)
                for key, child in value.items()
            )
        if isinstance(value, (list, tuple)):
            return any(
                self._contains_false_flag(child, f"{path}.{index}", explicit_absence_answer=explicit_absence_answer)
                for index, child in enumerate(value)
            )
        return False

    @staticmethod
    def _zero_count_empty_data_output(output: Any) -> bool:
        """Structured verified-empty API evidence: an explicit zero count plus empty data."""
        if not isinstance(output, dict):
            return False
        count_keys = ("result_count", "total", "total_count", "count", "num_results")
        zero_count = any(
            isinstance(output.get(key), int) and not isinstance(output.get(key), bool) and output.get(key) == 0
            for key in count_keys
        )
        if not zero_count:
            return False
        data_keys = ("data_json", "results_json", "items_json", "records_json", "data", "results", "items", "records")
        for key in data_keys:
            value = output.get(key)
            if isinstance(value, str) and value.strip() in {"[]", "{}"}:
                return True
            if isinstance(value, (list, dict)) and not value:
                return True
        return False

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
            if CompassEngine._zero_count_empty_data_output(output):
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

    def _goal_host_mentions(self) -> list[tuple[int, int, str]]:
        """Canonical hosts explicitly mentioned in the goal, with their text spans."""
        mentions: list[tuple[int, int, str]] = []
        seen: set[tuple[int, int]] = set()

        def add(match: re.Match[str], offset: int = 0) -> None:
            raw = match.group(0).rstrip(".,;:!?")
            try:
                host = canonical_site(raw)
            except (TypeError, ValueError):
                return
            span = (offset + match.start(), offset + match.start() + len(raw))
            if span not in seen:
                seen.add(span)
                mentions.append((span[0], span[1], host))

        for match in _GOAL_URL_RE.finditer(self._goal_text):
            add(match)
        # Bare domains are a fallback for goals that name hosts without a URL. Positions can be
        # slightly shifted when URLs are blanked, so they are used only as nearest-context hints.
        rest = _GOAL_URL_RE.sub(lambda match: " " * len(match.group(0)), self._goal_text)
        for literal in self._goal_existence_targets(rest.casefold()):
            rest = re.sub(re.escape(literal), lambda match: " " * len(match.group(0)), rest, flags=re.I)
        for match in _GOAL_DOMAIN_RE.finditer(rest):
            add(match)
        return mentions

    @staticmethod
    def _entity_matches_host(entity: str, host: str | None) -> bool:
        """Conservative project-name/host correspondence used only when the goal gives no URL binding."""
        if not entity or not host:
            return False
        try:
            canonical = canonical_site(host)
        except (TypeError, ValueError):
            return False
        bare = canonical.split(":", 1)[0]
        labels = [part for part in re.split(r"[.-]+", bare.casefold()) if part and part != "www"]
        entity_tokens = re.findall(r"[a-z0-9]+", entity.casefold())
        compact_entity = "".join(entity_tokens)
        if not compact_entity:
            return False
        if len(entity_tokens) == 1:
            token = entity_tokens[0]
            return token in labels
        compact_labels = {"".join(labels), *labels}
        return compact_entity in compact_labels

    @staticmethod
    def _goal_clause_spans(text: str) -> list[tuple[int, int]]:
        """Clause spans used for host binding; host-coordinating phrases start a new clause."""
        if not text:
            return [(0, 0)]
        cuts = {0, len(text)}
        for match in re.finditer(r";|\n|\.(?=\s|$)", text):
            cuts.add(match.end())
        host_ahead = r"(?=\s+(?:https?://|(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)+))"
        for match in re.finditer(r"(?i)(?:,\s*(?:and\s+)?|\band\s+)on" + host_ahead, text):
            cuts.add(match.start())
        ordered = sorted(cuts)
        spans: list[tuple[int, int]] = []
        for start, end in zip(ordered, ordered[1:]):
            if start < end:
                spans.append((start, end))
        return spans or [(0, len(text))]

    @staticmethod
    def _target_obligation_key(target: dict[str, Any]) -> tuple[str, str | None]:
        """Independent absence obligation: normalized target spelling plus normalized host binding."""
        hosts = sorted(str(host) for host in (target.get("hosts") or set()) if str(host))
        host = hosts[0] if len(hosts) == 1 else None
        return (str(target.get("key") or ""), host)

    def _assign_target_hosts(self, targets: list[dict[str, Any]]) -> None:
        mentions = self._goal_host_mentions()
        explicit_hosts = {host for _start, _end, host in mentions}
        clauses = self._goal_clause_spans(self._goal_text or "")

        def clause_index(span: tuple[int, int] | None) -> int | None:
            if not isinstance(span, tuple):
                return None
            for index, (start, end) in enumerate(clauses):
                if start <= span[0] < end:
                    return index
            return None

        for target in targets:
            assigned: set[str] = set()
            span = target.get("span")
            index = clause_index(span)
            clause_mentions = []
            if index is not None:
                clause_start, clause_end = clauses[index]
                clause_mentions = [
                    (start, end, host) for start, end, host in mentions
                    if clause_start <= start and end <= clause_end
                ]
            # Host binding is clause-scoped: a later "on host B" clause must never capture a
            # filename mentioned in an earlier clause merely because B is textually closer.
            entity_matches = {
                host for _start, _end, host in clause_mentions
                if self._entity_matches_host(target["entity"], host)
            }
            if len(entity_matches) == 1:
                assigned.update(entity_matches)
            elif isinstance(span, tuple) and clause_mentions:
                candidates: list[tuple[int, str]] = []
                for start, end, host in clause_mentions:
                    if end <= span[0]:
                        distance = span[0] - end
                    elif start >= span[1]:
                        distance = start - span[1]
                    else:
                        distance = 0
                    candidates.append((distance, host))
                if candidates:
                    candidates.sort(key=lambda item: item[0])
                    assigned.add(candidates[0][1])
            if not assigned and len(explicit_hosts) == 1:
                assigned.update(explicit_hosts)
            target["hosts"] = assigned

    def _finish_target_specs(self) -> list[dict[str, Any]]:
        """Distinct entity targets requested by the goal, with version identity when present."""
        targets = _extract_versioned_target_specs(self._goal_text)
        exact_existence_keys: set[str] = set()
        exact_occurrences = self._goal_existence_target_occurrences(self._goal_text or "")
        for literal, occurrence_span in sorted(exact_occurrences, key=lambda item: item[1]):
            spec = self._legacy_goal_absence_target(literal, span=occurrence_span)
            if spec is not None:
                exact_existence_keys.add(spec["key"])
                targets.insert(0, spec)
        leading_stopwords = {
            "a", "an", "and", "are", "as", "at", "be", "by", "check", "does", "do", "find", "for", "from",
            "in", "is", "it", "of", "on", "open", "or", "report", "return", "the", "to", "what", "which", "with",
        }
        phrases: list[tuple[str, tuple[int, int] | None]] = []
        versioned_spans = [target.get("span") for target in targets]
        for match in re.finditer(r"(['\"])(.*?)\1", self._goal_text):
            quoted = match.group(2).strip()
            if not quoted:
                continue
            span = match.span(2)
            overlaps_version = any(
                isinstance(version_span, tuple)
                and span[0] < version_span[1]
                and version_span[0] < span[1]
                for version_span in versioned_spans
            )
            quoted_version_keys = {spec["key"] for spec in _extract_versioned_target_specs(quoted)}
            existing_keys = {target["key"] for target in targets}
            if not overlaps_version and not (quoted_version_keys & existing_keys):
                phrases.append((quoted, span))
        if not targets and not phrases:
            for phrase in re.findall(r"\b[A-Z][\w-]*(?:\s+[A-Z][\w-]*)*\b", self._goal_text):
                words = phrase.strip().split()
                while words and words[0].casefold() in leading_stopwords:
                    words.pop(0)
                cleaned = " ".join(words).strip()
                if cleaned and cleaned.casefold() not in {"json", "url"}:
                    phrases.append((cleaned, None))
        for phrase, span in phrases:
            spec = _target_spec(phrase, allow_single_stopword=True, span=span)
            if spec is not None:
                targets.append(spec)
        unique: dict[tuple[str, tuple[int, int] | None], dict[str, Any]] = {}
        for target in targets:
            unique.setdefault((target["key"], target.get("span")), target)
        targets = list(unique.values())
        if exact_existence_keys:
            exact_targets = [target for target in targets if target.get("key") in exact_existence_keys]
            exact_entity_keys = {
                str(target.get("entity_key") or "") for target in exact_targets
            }

            def overlaps_exact(target: dict[str, Any]) -> bool:
                span = target.get("span")
                if not isinstance(span, tuple):
                    return False
                return any(
                    isinstance(exact.get("span"), tuple)
                    and span[0] < exact["span"][1]
                    and exact["span"][0] < span[1]
                    for exact in exact_targets
                )

            def shadowed_by_exact(target: dict[str, Any]) -> bool:
                if target.get("version_key"):
                    # A separately worded entity+version clause is a distinct request even when
                    # its entity prefix resembles an exact filename. Suppress it only when the
                    # spans themselves overlap.
                    return overlaps_exact(target)
                entity_key = str(target.get("entity_key") or "")
                return bool(entity_key and any(key.startswith(entity_key) for key in exact_entity_keys))

            targets = [
                target for target in targets
                if target.get("key") in exact_existence_keys or not shadowed_by_exact(target)
            ]
        self._assign_target_hosts(targets)
        obligations: dict[tuple[str, str | None], dict[str, Any]] = {}
        for target in targets:
            obligation = self._target_obligation_key(target)
            target["obligation_key"] = obligation
            obligations.setdefault(obligation, target)
        return list(obligations.values())

    def _finish_target_phrases(self) -> set[str]:
        """The target entity phrases requested by the goal itself.

        Receipt identities are deliberately not unioned in here: a positive receipt about B is not
        evidence that an empty search for B says anything about the different goal target A.
        """
        return {target["label"] for target in self._finish_target_specs()}

    @staticmethod
    def _scalar_values(value: Any):
        if isinstance(value, dict):
            for child in value.values():
                yield from CompassEngine._scalar_values(child)
        elif isinstance(value, (list, tuple)):
            for child in value:
                yield from CompassEngine._scalar_values(child)
        elif isinstance(value, (str, int, float)) and not isinstance(value, bool):
            yield str(value)

    @staticmethod
    def _canonical_host_or_none(value: Any) -> str | None:
        if not isinstance(value, str) or not value.strip():
            return None
        try:
            return canonical_site(value)
        except (TypeError, ValueError):
            return None

    def _receipt_hosts(self, receipt: dict[str, Any]) -> set[str]:
        """Verified execution-location hosts on a receipt; planner task text is deliberately absent."""
        final_host = self._canonical_host_or_none(receipt.get("final_url"))
        if final_host:
            # The verified final location is authoritative.  Do not let the planner-declared leaf
            # site launder a receipt that actually finished on another host.
            return {final_host}
        visited = receipt.get("visited_urls")
        if isinstance(visited, str):
            visited = [visited]
        if isinstance(visited, list) and visited:
            visited_host = self._canonical_host_or_none(visited[-1])
            if visited_host:
                return {visited_host}
        hosts: set[str] = set()
        for key in ("site",):
            host = self._canonical_host_or_none(receipt.get(key))
            if host:
                hosts.add(host)
        return hosts

    def _target_host_matches(self, target: dict[str, Any], host: str | None) -> bool:
        canonical = self._canonical_host_or_none(host)
        if not canonical:
            return False
        bound_hosts = target.get("hosts") or set()
        if bound_hosts:
            return any(host_matches(canonical, str(bound)) for bound in bound_hosts)
        return self._entity_matches_host(str(target.get("entity") or ""), canonical)

    def _target_identity_in_text(self, target: dict[str, Any], text: Any) -> bool:
        """Whether verified page/record text names the entity target itself."""
        if not isinstance(text, str) or not text.strip():
            return False
        normalized_text = _normalized_alnum_phrase(text)
        if not normalized_text:
            return False
        entity_key = str(target.get("entity_key") or "")
        version_key = target.get("version_key")
        if not version_key:
            return self._target_text_matches(str(target.get("entity") or target.get("label") or ""), text)
        entity_present = bool(entity_key) and bool(
            re.search(r"(?<![a-z0-9])" + re.escape(entity_key) + r"(?![a-z0-9])", normalized_text)
        )
        version_present = bool(version_key) and _target_version_in_text(target, text)
        return entity_present and version_present

    def _target_entity_in_text(self, target: dict[str, Any], text: Any) -> bool:
        if not isinstance(text, str) or not text.strip():
            return False
        entity = str(target.get("entity") or "")
        return bool(entity and self._target_text_matches(entity, text))

    def _targeted_evidence_values(self, output: Any, evidence: dict[str, Any]) -> list[str]:
        target_keys = ("query", "q", "target", "subject", "name", "title", "label", "item", "slug", "upc", "sku",
                       "version", "release_version")
        values: list[str] = []
        if isinstance(output, dict):
            for key in target_keys:
                values.extend(self._scalar_values(output.get(key)))
        for key in ("absence_target", "target_token", *target_keys):
            values.extend(self._scalar_values(evidence.get(key)))
        return values

    def _target_version_in_values(self, target: dict[str, Any], values: list[str]) -> bool:
        version_key = target.get("version_key")
        if not version_key:
            return False
        return any(_target_version_value_matches(target, value) for value in values)

    @staticmethod
    def _url_search_values(url: Any) -> list[str]:
        if not isinstance(url, str) or not url.strip():
            return []
        try:
            pairs = parse_qsl(urlparse(url).query, keep_blank_values=True)
        except (TypeError, ValueError):
            return []
        return [value for key, value in pairs if key.casefold() in {"q", "query", "search"} and value]

    @staticmethod
    def _echoed_search_values(value: Any):
        """Scalar values echoed under explicit q/query/search keys in structured receipt data."""
        if isinstance(value, dict):
            for key, child in value.items():
                if str(key).casefold() in {"q", "query", "search"}:
                    if isinstance(child, (str, int, float)) and not isinstance(child, bool):
                        yield str(child)
                    elif isinstance(child, (list, tuple)):
                        for item in child:
                            if isinstance(item, (str, int, float)) and not isinstance(item, bool):
                                yield str(item)
                else:
                    yield from CompassEngine._echoed_search_values(child)
        elif isinstance(value, (list, tuple)):
            for child in value:
                yield from CompassEngine._echoed_search_values(child)

    def _exact_query_absence_binding(self, target: dict[str, Any], receipt: dict[str, Any],
                                     evidence: dict[str, Any]) -> bool:
        """Exact host+query binding for structured zero-count/empty-data absence evidence."""
        output = receipt.get("output")
        if not self._zero_count_empty_data_output(output):
            return False
        bound_hosts = {
            host for host in (self._canonical_host_or_none(host) for host in (target.get("hosts") or set()))
            if host
        }
        if not bound_hosts:
            return False

        identity = plan_cache.receipt_record_identity(receipt) or {}
        identity_urls = [identity.get("source_url"), identity.get("canonical_url")] if isinstance(identity, dict) else []
        urls = [receipt.get("final_url"), *identity_urls]
        receipt_hosts = {
            host for host in (self._canonical_host_or_none(url) for url in urls)
            if host
        }
        if not receipt_hosts or receipt_hosts.isdisjoint(bound_hosts):
            return False

        expected = {
            str(target.get("label") or "").strip().casefold(),
            str(target.get("entity") or "").strip().casefold(),
            str(target.get("key") or "").strip().casefold(),
        } - {""}
        if not expected:
            return False

        query_values: list[str] = []
        for url in urls:
            query_values.extend(self._url_search_values(url))
        query_values.extend(self._echoed_search_values(output))
        query_values.extend(self._echoed_search_values(evidence))
        if isinstance(identity, dict):
            for row in identity.get("bindings") if isinstance(identity.get("bindings"), list) else []:
                if not isinstance(row, dict):
                    continue
                parameter = str(row.get("param") or row.get("kind") or "").casefold()
                if parameter in {"q", "query", "search"}:
                    query_values.extend(self._scalar_values(row.get("value")))
        return any(value.strip().casefold() in expected for value in query_values)

    def _leaf_entity_bound(self, target: dict[str, Any], receipt: dict[str, Any]) -> bool:
        """Bind a leaf to the target by verified location or page/record identity, never task text."""
        host_bound = any(self._target_host_matches(target, host) for host in self._receipt_hosts(receipt))
        if target.get("hosts"):
            # An explicit goal URL/host is the source binding for that target. Page identity can
            # corroborate a receipt on that host, but cannot rebind absence evidence to another host.
            return host_bound
        if host_bound:
            return True
        final_url = receipt.get("final_url")
        if self._target_entity_in_text(target, final_url):
            return True
        for key in ("final_title", "verifier_quote", "page_excerpt", "page_text_excerpt"):
            if self._target_entity_in_text(target, receipt.get(key)):
                return True
        evidence = receipt.get("evidence") if isinstance(receipt.get("evidence"), dict) else {}
        for key in ("quote", "verifier_quote", "page_excerpt", "page_text_excerpt", "title"):
            if self._target_entity_in_text(target, evidence.get(key)):
                return True
        output = receipt.get("output")
        if isinstance(output, dict):
            for key in ("name", "title", "label", "subject", "product", "project"):
                if self._target_entity_in_text(target, output.get(key)):
                    return True
        return False

    def _target_version_in_receipt_identity(self, target: dict[str, Any], receipt: dict[str, Any]) -> bool:
        """Whether the verified location/page identity itself names the target version."""
        if not target.get("version_key"):
            return False
        texts = [receipt.get("final_url"), receipt.get("final_title"), receipt.get("verifier_quote"),
                 receipt.get("page_excerpt"), receipt.get("page_text_excerpt")]
        evidence = receipt.get("evidence") if isinstance(receipt.get("evidence"), dict) else {}
        texts.extend(evidence.get(key) for key in ("quote", "verifier_quote", "page_excerpt", "page_text_excerpt", "title"))
        return any(_target_version_in_text(target, text) for text in texts)

    def _target_metadata_contradicts(self, target: dict[str, Any], value: Any) -> bool:
        """Explicit alphabetic target metadata naming a different subject, ignoring bare versions."""
        if self._target_entity_in_text(target, value):
            return False
        text = str(value or "").strip()
        normalized = _normalized_alnum_phrase(text)
        if not normalized or not re.search(r"[a-z]", normalized):
            return False
        version = _TARGET_VERSION_PATTERN
        if re.fullmatch(rf"(?:(?:major|minor|patch|version|release)\s+)?{version}", text, re.I):
            return False
        return True

    def _direct_leaf_covers_target(self, target: dict[str, Any], receipt: dict[str, Any],
                                   evidence: dict[str, Any], evidence_targets: list[str],
                                   *, action: dict[str, Any] | None = None,
                                   single_unbound_target: bool = False,
                                   all_targets: list[dict[str, Any]] | None = None) -> bool:
        """Whether one verified absence receipt is target-bound enough to count directly."""
        if target.get("hosts") and not self._leaf_entity_bound(target, receipt):
            # A target tied to a goal URL is covered only by evidence actually verified on that host.
            # Even structured absence metadata cannot rebind a foreign-site receipt to this target.
            return False
        values = self._targeted_evidence_values(receipt.get("output"), evidence)
        other_bound = any(
            self._target_obligation_key(other) != self._target_obligation_key(target) and self._leaf_entity_bound(other, receipt)
            for other in (all_targets or [])
        )
        if other_bound and not self._leaf_entity_bound(target, receipt):
            # When the verified location/page identity belongs to another goal target, structured
            # absence metadata cannot be rebound back to this target.
            return False
        if self._exact_query_absence_binding(target, receipt, evidence):
            return True
        if evidence.get("absence_verified") is True and evidence_targets:
            high_intent_metadata: list[str] = []
            for key in ("absence_target", "target_token", "target", "subject", "query", "q"):
                high_intent_metadata.extend(self._scalar_values(evidence.get(key)))
            if any(self._target_metadata_contradicts(target, value) for value in high_intent_metadata):
                return False
            if any(self._target_identity_in_text(target, value) for value in evidence_targets):
                return True
            entity_evidence = any(self._target_entity_in_text(target, value) for value in evidence_targets)
            version_key = target.get("version_key")
            version_evidence = not version_key or any(
                _target_version_value_matches(target, value) for value in evidence_targets
            )
            if entity_evidence:
                # Structured verifier metadata may split the entity and version across fields.
                return bool(version_evidence)
            other_entity = any(
                other is not target and self._target_obligation_key(other) != self._target_obligation_key(target)
                and self._target_entity_in_text(other, value)
                for other in (all_targets or []) for value in evidence_targets
            )
            if other_entity:
                return False
        if any(self._target_identity_in_text(target, value) for value in values):
            return True
        # A host/page binding proves the entity; a structured query/target value in the verified
        # output or absence metadata proves which version was tested. Planner-authored task text is
        # never a substitute for either half.
        if (self._leaf_entity_bound(target, receipt)
                and (self._target_version_in_values(target, values)
                     or self._target_version_in_receipt_identity(target, receipt))):
            return True
        # Legacy unscoped lookups name exactly one target and no host.  A verified empty extraction is
        # the leaf's direct absence verdict only when the verified leaf request itself names that same
        # sole subject.  Explicit target metadata still has to match when present, so contradictory
        # metadata or an unrelated/category search never benefits from this compatibility fallback.
        task_text = action.get("task") if isinstance(action, dict) else None
        return bool(
            single_unbound_target
            and not values
            and not evidence_targets
            and self._target_identity_in_text(target, task_text)
        )

    def _input_has_reference(self, value: Any) -> bool:
        if self._reference_token(value) is not None:
            return True
        if isinstance(value, dict):
            return any(self._input_has_reference(child) for child in value.values())
        if isinstance(value, (list, tuple)):
            return any(self._input_has_reference(child) for child in value)
        return False

    def _input_is_planner_constant(self, raw_inputs: dict[str, Any], name: str) -> bool:
        if name not in raw_inputs or self._input_has_reference(raw_inputs.get(name)):
            return False
        origin_paths = self._flatten_origin_shape(self._planner_input_origin_shape(raw_inputs.get(name)))
        return origin_paths is not None and not origin_paths

    def _target_operand_value_matches(self, target: dict[str, Any], value: Any) -> bool:
        """Whether a resolved filter operand is exactly the requested target value."""
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            return False
        text = str(value).strip()
        if not text:
            return False

        def url_terminal_matches() -> bool:
            """Accept an exact target URL on the target's own host as that target's identity."""
            parsed = urlparse(text)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                return False
            url_host = normalize_host(parsed.netloc) or parsed.hostname.lower()
            hosts = {str(host) for host in (target.get("hosts") or set())}
            if not hosts or not any(host_matches(url_host, host) for host in hosts):
                return False
            terminal = unquote(parsed.path.rstrip("/").rsplit("/", 1)[-1]).strip()
            return bool(terminal and terminal != text and self._target_operand_value_matches(target, terminal))

        if target.get("version_key"):
            if _exact_target_version_value_matches(target, text):
                return True
            if (self._target_entity_in_text(target, text)
                    and _exact_target_version_in_text(target, text)):
                return True
            return url_terminal_matches()
        normalized = _normalized_alnum_phrase(text)
        expected = {
            str(target.get("entity_key") or ""),
            _normalized_alnum_phrase(target.get("label") or ""),
        }
        return bool(normalized) and (normalized in expected or url_terminal_matches())

    def _valid_target_operand(self, node: ast.AST, target: dict[str, Any], inputs: dict[str, Any],
                              raw_inputs: dict[str, Any], collection_inputs: set[str]) -> bool:
        """Evaluate an operand only when it is planner-constant and independent of the filtered rows."""
        operand_inputs = _ast_input_names(node)
        if operand_inputs & collection_inputs:
            return False
        for name in operand_inputs:
            if name not in inputs or not self._input_is_planner_constant(raw_inputs, name):
                return False
        try:
            value = evaluate(ast.unparse(node), inputs)
        except Exception:  # noqa: BLE001 - an unprovable operand is simply not target evidence
            return False
        return self._target_operand_value_matches(target, value)

    def _target_row_equality(self, node: ast.AST, target: dict[str, Any], inputs: dict[str, Any],
                             raw_inputs: dict[str, Any], collection_inputs: set[str],
                             row_names: set[str]) -> bool:
        """Whether one comprehension condition is a row-field equality test against the target."""
        if not isinstance(node, ast.Compare) or len(node.ops) != 1 or not isinstance(node.ops[0], ast.Eq):
            return False
        sides = ((node.left, node.comparators[0]), (node.comparators[0], node.left))
        for target_node, row_node in sides:
            row_is_local = any(
                isinstance(child, ast.Name) and child.id in row_names
                for child in ast.walk(row_node)
            )
            if (row_is_local
                    and _target_row_field_is_plausible(row_node, row_names, target)
                    and self._valid_target_operand(
                        target_node, target, inputs, raw_inputs, collection_inputs)):
                return True
        return False

    def _comprehension_filter_inputs(self, node: ast.AST, target: dict[str, Any], inputs: dict[str, Any],
                                     raw_inputs: dict[str, Any]) -> set[str] | None:
        """Collection inputs for ``[row for row in rows if row[field] == target]``-shaped filters."""
        if not isinstance(node, (ast.ListComp, ast.SetComp)) or len(node.generators) != 1:
            return None
        generator = node.generators[0]
        if generator.is_async:
            return None
        collection_inputs = _ast_input_names(generator.iter)
        if not collection_inputs:
            return None
        row_names = _ast_pattern_names(generator.target)
        if len(generator.ifs) != 1:
            return None
        if self._target_row_equality(
                generator.ifs[0], target, inputs, raw_inputs, collection_inputs, row_names):
            return collection_inputs
        return None

    def _where_filter_inputs(self, node: ast.AST, target: dict[str, Any], inputs: dict[str, Any],
                             raw_inputs: dict[str, Any]) -> set[str] | None:
        """Collection inputs for ``where(rows, field, '==', target)``."""
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name) or node.func.id != "where":
            return None
        if len(node.args) != 4 or node.keywords:
            return None
        field_node = node.args[1]
        operator_node = node.args[2]
        if not isinstance(operator_node, ast.Constant) or str(operator_node.value).casefold() != "==":
            return None
        field = _ast_string_constant(field_node)
        if field is None or not _target_identity_field_plausible(field, target):
            return None
        collection_inputs = _ast_input_names(node.args[0])
        if not collection_inputs:
            return None
        if self._valid_target_operand(node.args[3], target, inputs, raw_inputs, collection_inputs):
            return collection_inputs
        return None

    def _target_filter_inputs(self, node: ast.AST, target: dict[str, Any], inputs: dict[str, Any],
                              raw_inputs: dict[str, Any]) -> set[str] | None:
        return (
            self._where_filter_inputs(node, target, inputs, raw_inputs)
            or self._comprehension_filter_inputs(node, target, inputs, raw_inputs)
        )

    def _collection_inputs(self, node: ast.AST, inputs: dict[str, Any]) -> set[str]:
        """Input names for an expression that resolves to a list/tuple collection."""
        names = _ast_input_names(node)
        if not names:
            return set()
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            return names
        try:
            value = evaluate(ast.unparse(node), inputs)
        except Exception:  # noqa: BLE001 - unprovable expressions are not verified collections
            return set()
        return names if isinstance(value, (list, tuple)) else set()

    def _first_filter_inputs(self, node: ast.AST, target: dict[str, Any], inputs: dict[str, Any],
                             raw_inputs: dict[str, Any]) -> set[str] | None:
        """Collection inputs when ``first(filter)`` yields None exactly because the filter is empty."""
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name) or node.func.id != "first":
            return None
        if not node.args:
            return None
        default_is_none = len(node.args) == 1
        if len(node.args) == 2:
            default_is_none = isinstance(node.args[1], ast.Constant) and node.args[1].value is None
        if len(node.args) > 2:
            return None
        for keyword in node.keywords:
            if keyword.arg != "default" or not isinstance(keyword.value, ast.Constant) or keyword.value.value is not None:
                return None
            default_is_none = True
        if not default_is_none:
            return None
        return self._target_filter_inputs(node.args[0], target, inputs, raw_inputs)

    def _generator_presence_inputs(self, node: ast.AST, target: dict[str, Any], inputs: dict[str, Any],
                                   raw_inputs: dict[str, Any]) -> set[str] | None:
        """Collection inputs for ``any(row[field] == target for row in rows)``."""
        if not isinstance(node, ast.GeneratorExp) or len(node.generators) != 1:
            return None
        generator = node.generators[0]
        if generator.is_async or generator.ifs:
            return None
        collection_inputs = _ast_input_names(generator.iter)
        if not collection_inputs:
            return None
        row_names = _ast_pattern_names(generator.target)
        if self._target_row_equality(
                node.elt, target, inputs, raw_inputs, collection_inputs, row_names):
            return collection_inputs
        return None

    @staticmethod
    def _reverse_comparison(op: ast.cmpop) -> ast.cmpop:
        if isinstance(op, ast.Lt):
            return ast.Gt()
        if isinstance(op, ast.LtE):
            return ast.GtE()
        if isinstance(op, ast.Gt):
            return ast.Lt()
        if isinstance(op, ast.GtE):
            return ast.LtE()
        return op

    def _len_zero_polarity(self, op: ast.cmpop, count: Any) -> str | None:
        if isinstance(count, bool) or not isinstance(count, int):
            return None
        if count == 0:
            if isinstance(op, ast.Eq):
                return "absence"
            if isinstance(op, (ast.NotEq, ast.Gt)):
                return "presence"
            if isinstance(op, ast.LtE):
                return "absence"
        elif count == 1:
            if isinstance(op, ast.GtE):
                return "presence"
            if isinstance(op, ast.Lt):
                return "absence"
        return None

    def _membership_polarity(self, node: ast.AST, target: dict[str, Any], inputs: dict[str, Any],
                             raw_inputs: dict[str, Any]) -> tuple[str, set[str]] | None:
        """Polarity of an exact target-membership boolean, and the collection inputs it tests.

        ``presence`` means the boolean is true when the target is present; ``absence`` means it is
        true when the target is absent.  Only the former can certify absence when its value is false.
        """
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            inner = self._membership_polarity(node.operand, target, inputs, raw_inputs)
            if inner is None:
                return None
            polarity, names = inner
            return ("absence" if polarity == "presence" else "presence"), names

        filter_inputs = self._target_filter_inputs(node, target, inputs, raw_inputs)
        if filter_inputs:
            return "presence", filter_inputs

        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and len(node.args) == 1 and not node.keywords:
            if node.func.id == "bool":
                inner_inputs = self._target_filter_inputs(node.args[0], target, inputs, raw_inputs)
                if inner_inputs:
                    return "presence", inner_inputs
            if node.func.id == "any":
                inner_inputs = self._generator_presence_inputs(node.args[0], target, inputs, raw_inputs)
                if inner_inputs:
                    return "presence", inner_inputs

        if not isinstance(node, ast.Compare) or len(node.ops) != 1 or len(node.comparators) != 1:
            return None
        op = node.ops[0]
        left = node.left
        right = node.comparators[0]

        if isinstance(op, (ast.In, ast.NotIn)):
            collection_inputs = self._collection_inputs(right, inputs)
            if collection_inputs and self._valid_target_operand(
                    left, target, inputs, raw_inputs, collection_inputs):
                return ("presence" if isinstance(op, ast.In) else "absence"), collection_inputs
            return None

        none_on_left = isinstance(left, ast.Constant) and left.value is None
        none_on_right = isinstance(right, ast.Constant) and right.value is None
        if none_on_left != none_on_right:
            first_node = right if none_on_left else left
            first_inputs = self._first_filter_inputs(first_node, target, inputs, raw_inputs)
            if first_inputs:
                if isinstance(op, (ast.Is, ast.Eq)):
                    return "absence", first_inputs
                if isinstance(op, (ast.IsNot, ast.NotEq)):
                    return "presence", first_inputs
            return None

        left_len = isinstance(left, ast.Call) and isinstance(left.func, ast.Name) and left.func.id == "len"
        right_len = isinstance(right, ast.Call) and isinstance(right.func, ast.Name) and right.func.id == "len"
        if left_len == right_len:
            return None
        len_node = left if left_len else right
        count_node = right if left_len else left
        if (not isinstance(len_node, ast.Call) or len(len_node.args) != 1 or len_node.keywords
                or not isinstance(count_node, ast.Constant)):
            return None
        len_inputs = self._target_filter_inputs(len_node.args[0], target, inputs, raw_inputs)
        if not len_inputs:
            return None
        effective_op = op if left_len else self._reverse_comparison(op)
        polarity = self._len_zero_polarity(effective_op, count_node.value)
        return (polarity, len_inputs) if polarity else None

    def _none_if_absent_inputs(self, node: ast.AST, target: dict[str, Any], inputs: dict[str, Any],
                               raw_inputs: dict[str, Any]) -> set[str] | None:
        """Collection inputs when this exact output node is None only because target filtering is empty."""
        return self._first_filter_inputs(node, target, inputs, raw_inputs)

    def _compute_output_absence_inputs(self, target: dict[str, Any], action: dict[str, Any],
                                       output_path: tuple[str, ...], output_value: Any) -> set[str] | None:
        """Collection inputs when one exact false/None output node is a target-specific absence test.

        The check is purely AST-based.  Expression comments and sibling output expressions have no
        representation here and therefore cannot launder an unrelated row-count comparison.
        """
        expression = str(action.get("expression") or "")
        try:
            tree = parse_compute_expression(expression)
        except (SyntaxError, ValueError):
            return None
        output_node = _ast_output_node_at_path(tree.body, output_path)
        if output_node is None:
            return None
        raw_inputs = action.get("inputs") if isinstance(action.get("inputs"), dict) else {}
        try:
            inputs = self._resolve_refs(raw_inputs)
        except ResolutionError:
            return None
        if not isinstance(inputs, dict):
            return None
        if output_value is False:
            proof = self._membership_polarity(output_node, target, inputs, raw_inputs)
            if proof is not None and proof[0] == "presence":
                return proof[1]
            return None
        if output_value is None:
            return self._none_if_absent_inputs(output_node, target, inputs, raw_inputs)
        return None

    def _input_origin_roots(self, value: Any) -> set[str]:
        """Receipt roots structurally referenced by one planner input value."""
        roots: set[str] = set()
        token = self._reference_token(value)
        if token is not None:
            parts = token.strip().lstrip("@").split(".")
            if parts and parts[0]:
                roots.add(parts[0])
        if isinstance(value, dict):
            for child in value.values():
                roots.update(self._input_origin_roots(child))
        elif isinstance(value, (list, tuple)):
            for child in value:
                roots.update(self._input_origin_roots(child))
        origin_paths = self._flatten_origin_shape(self._planner_input_origin_shape(value))
        for origin in origin_paths or ():
            root = self._canonical_origin_path(origin).split(".", 1)[0]
            if root:
                roots.add(root)
        return roots

    def _filter_inputs_include_root(self, raw_inputs: dict[str, Any], input_names: set[str], root: str) -> bool:
        for name in input_names:
            if name in raw_inputs and root in self._input_origin_roots(raw_inputs.get(name)):
                return True
        return False

    @staticmethod
    def _false_flag_paths(value: Any, path: tuple[str, ...] = ()) -> list[tuple[str, ...]]:
        if value is False:
            key = path[-1] if path else "found"
            tokens = {part for part in re.split(r"[^a-z0-9]+", str(key).casefold()) if part}
            return [path] if not path or tokens & {"found", "exists", "present"} else []
        if isinstance(value, dict):
            out: list[tuple[str, ...]] = []
            for key, child in value.items():
                out.extend(CompassEngine._false_flag_paths(child, path + (str(key),)))
            return out
        if isinstance(value, (list, tuple)):
            out = []
            for index, child in enumerate(value):
                out.extend(CompassEngine._false_flag_paths(child, path + (str(index),)))
            return out
        return []

    @staticmethod
    def _none_output_paths(value: Any, path: tuple[str, ...] = ()) -> list[tuple[str, ...]]:
        if value is None:
            return [path]
        if isinstance(value, dict):
            out: list[tuple[str, ...]] = []
            for key, child in value.items():
                out.extend(CompassEngine._none_output_paths(child, path + (str(key),)))
            return out
        if isinstance(value, (list, tuple)):
            out = []
            for index, child in enumerate(value):
                out.extend(CompassEngine._none_output_paths(child, path + (str(index),)))
            return out
        return []

    def _compute_absence_coverage(self, sources: frozenset[str] | set[str] | None,
                                  targets: list[dict[str, Any]], covered: set[str]) -> None:
        """Add target keys covered only by exact false/None membership-test output expressions."""
        trace_by_id = {trace.action_id: trace for trace in self.traces}
        for source in sources or ():
            rec = self.values.get(str(source)) or {}
            if rec.get("type") != "compute" or rec.get("status") != "ok":
                continue
            compute_trace = trace_by_id.get(str(source))
            compute_action = compute_trace.action if compute_trace is not None and isinstance(compute_trace.action, dict) else {}
            output = rec.get("output")
            evidence_paths = [(path, False) for path in self._false_flag_paths(output)]
            evidence_paths.extend((path, None) for path in self._none_output_paths(output))
            if not evidence_paths:
                continue
            raw_inputs = compute_action.get("inputs") if isinstance(compute_action.get("inputs"), dict) else {}
            expr = str(compute_action.get("expression") or "")
            try:
                tree = parse_compute_expression(expr)
                inputs = self._resolve_refs(raw_inputs)
            except (SyntaxError, ValueError, ResolutionError):
                continue
            if not isinstance(inputs, dict):
                continue
            for target in targets:
                if self._target_obligation_key(target) in covered:
                    continue
                for output_path, expected_value in evidence_paths:
                    filter_inputs = self._compute_output_absence_inputs(
                        target, compute_action, output_path, expected_value)
                    if not filter_inputs:
                        continue
                    output_node = _ast_output_node_at_path(tree.body, output_path)
                    if output_node is None:
                        continue
                    scoped_shape = _origin_shape_at(rec.get("origin_shape"), list(output_path))
                    origin_paths = self._flatten_origin_shape(scoped_shape)
                    if origin_paths is None and not output_path:
                        origin_paths = self._flatten_origin_shape(rec.get("origin_shape"))
                    if not origin_paths:
                        continue
                    for origin in origin_paths:
                        root = self._canonical_origin_path(origin).split(".", 1)[0]
                        if not self._filter_inputs_include_root(raw_inputs, filter_inputs, root):
                            continue
                        leaf_trace = trace_by_id.get(root)
                        if leaf_trace is None or leaf_trace.action_type not in LEAF_ACTION_TYPES or leaf_trace.status != "ok":
                            continue
                        receipt = leaf_trace.receipt if isinstance(leaf_trace.receipt, dict) else {}
                        leaf_action = leaf_trace.action if isinstance(leaf_trace.action, dict) else {}
                        listing = receipt.get("output")
                        if (self._leaf_covers_full_listing(leaf_action, receipt)
                                and isinstance(listing, list)
                                and self._full_listing_input_names(
                                    output_node, filter_inputs, raw_inputs, root, listing, inputs)
                                and self._target_absent_in_listing(target, listing)
                                and self._leaf_entity_bound(target, receipt)):
                            covered.add(self._target_obligation_key(target))
                            break
                    if self._target_obligation_key(target) in covered:
                        break

    def _absence_target_coverage(self, sources: frozenset[str] | set[str] | None) -> tuple[list[dict[str, Any]], set[str]]:
        """Verified absence coverage keyed independently for every distinct goal target."""
        targets = self._finish_target_specs()
        covered: set[str] = set()
        if not targets:
            return targets, covered
        single_unbound = len(targets) == 1 and not targets[0].get("hosts") and not targets[0].get("version_key")
        for action, receipt in self._cited_leaf_evidence(sources):
            output = receipt.get("output")
            evidence = dict(receipt.get("evidence") or {}) if isinstance(receipt.get("evidence"), dict) else {}
            raw_contract = receipt.get("raw_contract") if isinstance(receipt.get("raw_contract"), dict) else {}
            if isinstance(raw_contract.get("evidence"), dict):
                evidence.update(raw_contract["evidence"])
            if not self._verified_absence_output(output, str(receipt.get("status") or ""), evidence):
                continue
            evidence_targets: list[str] = []
            if evidence.get("absence_verified") is True:
                for key in ("absence_target", "target_token", "query", "q", "target", "subject", "name",
                            "title", "label", "item", "slug", "upc", "sku"):
                    evidence_targets.extend(self._scalar_values(evidence.get(key)))
            for target in targets:
                if (target["key"] not in covered
                        and self._direct_leaf_covers_target(target, receipt, evidence, evidence_targets,
                                                            action=action,
                                                            single_unbound_target=single_unbound,
                                                            all_targets=targets)):
                    covered.add(self._target_obligation_key(target))
        self._compute_absence_coverage(sources, targets, covered)
        return targets, covered

    def _target_specific_absence_evidence(self, sources: frozenset[str] | set[str] | None) -> bool:
        targets, covered = self._absence_target_coverage(sources)
        return bool(targets) and len(covered) == len({self._target_obligation_key(target) for target in targets})

    def _target_key_for_result_path(self, path: str, targets: list[dict[str, Any]]) -> str | None:
        """The single target subject named by a result key, or the sole target when unambiguous."""
        if len(targets) == 1:
            return self._target_obligation_key(targets[0])
        path_tokens = re.findall(r"[a-z0-9]+", path.casefold())
        matches: list[str] = []
        for target in targets:
            entity_tokens = re.findall(r"[a-z0-9]+", str(target.get("entity") or "").casefold())
            if not entity_tokens:
                continue
            width = len(entity_tokens)
            if any(path_tokens[index:index + width] == entity_tokens for index in range(0, len(path_tokens) - width + 1)):
                matches.append(self._target_obligation_key(target))
        return matches[0] if len(matches) == 1 else None

    @staticmethod
    def _goal_existence_target_occurrences(goal_text: str) -> list[tuple[str, tuple[int, int]]]:
        """Every explicit existence-target occurrence, preserving repeated spellings and spans."""
        if not goal_text:
            return []
        found: list[tuple[str, tuple[int, int]]] = []
        seen_spans: set[tuple[int, int]] = set()
        item_nouns = r"(?:file|archive|package|release|version|item|entry|record|rfc|document|artifact|tarball)"
        token_pat = r"(?:['\"]([^'\"]{2,120})['\"]|([a-z0-9][a-z0-9._/-]*[\d._/-][a-z0-9._/-]*))"
        patterns = (
            rf"\b(?:whether|if)\s+(?:the\s+)?(?:exact\s+)?(?:{item_nouns}\s+)?{token_pat}\s+"
            r"(?:exists?|is\s+(?:listed|present|available|found|in\b))",
            rf"\b(?:check\s+(?:for|whether)|look\s+(?:for|up)|search\s+for|find|locate|contains?)\s+"
            rf"(?:the\s+)?(?:exact\s+)?(?:{item_nouns}\s+)?{token_pat}",
        )
        for pat in patterns:
            for m in re.finditer(pat, goal_text, re.I):
                group_index = 1 if m.group(1) is not None else 2
                segment = m.group(group_index) or ""
                raw = segment.strip().rstrip(".?!,;:")
                if not (len(raw) >= 3 and not raw.startswith(("http://", "https://", "/"))
                        and not raw.endswith("/")):
                    continue
                offset = segment.casefold().find(raw.casefold())
                if offset < 0:
                    offset = 0
                start = m.start(group_index) + offset
                span = (start, start + len(raw))
                if span not in seen_spans:
                    seen_spans.add(span)
                    found.append((raw.casefold(), span))

        existence_task = re.search(
            r"\b(?:whether|if)\b[^.?;\n]*\b(?:exists?|listed|present|available|found)\b"
            r"|\b(?:do|does|is|are)\b[^.?;\n]*\b(?:exists?|listed|present|available|found)\b"
            r"|\b(?:absent|missing|not\s+found|not\s+listed|not\s+present|unavailable)\b",
            goal_text, re.I,
        )
        if existence_task:
            url_pattern = r"(?:https?://[^\s\"'<>]+|(?<!\w)/[^\s\"'<>?]*\?[^\s\"'<>]+)"
            for url_match in re.finditer(url_pattern, goal_text):
                url_text = url_match.group(0).rstrip(".,;:!?)")
                try:
                    query = urlparse(url_text).query
                except (TypeError, ValueError):
                    continue
                for raw_pair in query.split("&"):
                    raw_key, separator, raw_value = raw_pair.partition("=")
                    if not separator or unquote_plus(raw_key).casefold() not in {"q", "query", "search"}:
                        continue
                    value = unquote_plus(raw_value).strip()
                    if len(value) < 2:
                        continue
                    value_offset = url_text.find(raw_value, max(0, url_text.find(raw_key)))
                    if value_offset < 0:
                        value_offset = url_text.find(raw_value)
                    if value_offset < 0:
                        continue
                    start = url_match.start() + value_offset
                    span = (start, start + len(raw_value))
                    if span not in seen_spans:
                        seen_spans.add(span)
                        found.append((value.casefold(), span))
        return sorted(found, key=lambda item: item[1])

    @classmethod
    def _goal_existence_target_spans(cls, goal_text: str) -> dict[str, tuple[int, int]]:
        """First explicit existence-target span keyed case-insensitively (compatibility helper)."""
        found: dict[str, tuple[int, int]] = {}
        for literal, span in cls._goal_existence_target_occurrences(goal_text):
            found.setdefault(literal, span)
        return found

    @classmethod
    def _goal_existence_targets(cls, goal_lower: str) -> set[str]:
        """Explicit item/file/version targets named by an existence/absence clause in the goal."""
        return set(cls._goal_existence_target_spans(goal_lower))

    @classmethod
    def _goal_literal_present(cls, literal: Any, goal_lower: str,
                              excluded_hosts: set[str] | None = None,
                              excluded_paths: set[str] | None = None) -> bool:
        """Whether a candidate membership literal matches the exact requested item in the goal.

        Accepts sentence-final periods (e.g. ``hello-99.0.0.tar.gz.``) without matching a longer
        filename suffix (``hello-99.0.0.tar.gz.sig``). Rejects URLs, directory paths (such as
        ``/gnu/hello/`` or ``gnu/hello/``), hostnames (e.g. ``ftp.gnu.org``), and plain unquoted
        English words without identifier structure. When the goal explicitly names existence
        target(s), only those requested targets are accepted.
        """
        text = str(literal or "").strip()
        if len(text) < 3 or not goal_lower:
            return False
        low = text.casefold()
        if low.startswith(("http://", "https://", "/")) or low.endswith("/"):
            return False
        if excluded_hosts and low in excluded_hosts:
            return False
        if excluded_paths and low.strip("/") in excluded_paths:
            return False
        explicit_targets = cls._goal_existence_targets(goal_lower)
        if explicit_targets and low not in explicit_targets:
            return False
        pattern = r"(?<![\w.-])" + re.escape(low) + r"(?!(?:[\w-]|\.\w))"
        if re.search(pattern, goal_lower) is None:
            return False
        quoted = bool(re.search(r"['\"]\s*" + re.escape(low) + r"\s*['\"]", goal_lower))
        if not quoted and re.fullmatch(
            r"[a-z0-9-]+(?:\.[a-z0-9-]+)+\.(?:com|org|net|edu|gov|io|co|uk|de|fr|jp|dev|app|test|example|localhost)",
            low,
        ):
            return False
        if quoted:
            return True
        return bool(re.search(r"[\d._/-]", text))

    @staticmethod
    def _leaf_covers_full_listing(leaf_action: dict[str, Any], receipt: dict[str, Any]) -> bool:
        """True only when the verified leaf receipt explicitly requested and returned a complete listing."""
        if receipt.get("ok") is not True or receipt.get("verified") is not True:
            return False
        listing = receipt.get("output")
        if not isinstance(listing, list) or len(listing) == 0:
            return False
        if str(leaf_action.get("task_kind") or "").strip().casefold() == "extract_value":
            return False
        for container in (leaf_action.get("output_schema"), leaf_action.get("postcondition")):
            if isinstance(container, dict) and container.get("max_items") is not None:
                try:
                    cap = int(container["max_items"])
                except (TypeError, ValueError):
                    return False
                if cap <= 1 or len(listing) >= cap:
                    return False
        task = str(leaf_action.get("task") or "")
        qty = r"(?:one|two|three|four|five|six|seven|eight|nine|ten|\d+)"
        partial_re = re.compile(
            rf"\b(?:only\s+(?:the\s+)?(?:first|top|last|{qty})|"
            rf"(?:the\s+)?first\s+(?:row|file|item|entry|record|{qty})|"
            rf"(?:top|last)\s+{qty}|limit(?:ed)?\s+to\s+{qty}|up\s+to\s+{qty}|at\s+most\s+{qty}|"
            r"sample\s+of|subset\s+of|single\s+(?:row|file|item|entry|record))\b",
            re.I,
        )
        if partial_re.search(task):
            return False
        exhaustive_re = re.compile(r"\b(?:all|every|complete|exhaustive|full|entire)\b", re.I)
        return bool(exhaustive_re.search(task))

    @staticmethod
    def _full_listing_input_names(node: ast.AST, filter_inputs: set[str], raw_inputs: dict[str, Any],
                                  root: str, receipt_output: list[Any], inputs: dict[str, Any]) -> bool:
        """True only when the entire AST path from the leaf listing to the membership test is untruncated."""
        full_refs = {f"@{root}", f"@{root}.output"}
        valid_names = {
            name for name in filter_inputs
            if str(raw_inputs.get(name) or "").strip() in full_refs
            and isinstance(inputs.get(name), list)
            and len(inputs.get(name) or ()) == len(receipt_output)
        }
        if not valid_names:
            return False
        parent_map: dict[int, ast.AST] = {}
        for parent in ast.walk(node):
            for child in ast.iter_child_nodes(parent):
                parent_map[id(child)] = parent
        seen_valid = False
        for child in ast.walk(node):
            if not (isinstance(child, ast.Name) and child.id in valid_names):
                continue
            seen_valid = True
            parent = parent_map.get(id(child))
            if isinstance(parent, ast.Call):
                fn = parent.func
                fn_name = fn.id if isinstance(fn, ast.Name) else ""
                if fn_name not in {"where", "pluck"} or not parent.args or parent.args[0] is not child:
                    return False
            elif isinstance(parent, ast.comprehension):
                if parent.iter is not child:
                    return False
            elif not isinstance(parent, ast.Compare):
                return False
            # Walk the FULL ancestor chain up to `node` to reject pre-filtering/re-wrapping/truncation
            # such as `where([first(where(rows, ...))], ...)` or `rows[:1]`.
            where_count = 0
            saw_terminal_first = False
            cur: ast.AST | None = parent
            while cur is not None:
                if isinstance(cur, (ast.Subscript, ast.List, ast.Tuple, ast.Set)):
                    return False
                if isinstance(cur, ast.Call):
                    fn = cur.func
                    cname = fn.id if isinstance(fn, ast.Name) else ""
                    if cname == "where":
                        where_count += 1
                        if where_count > 1 or saw_terminal_first:
                            return False
                    elif cname == "first":
                        if saw_terminal_first:
                            return False
                        saw_terminal_first = True
                        # `first(where(rows, ...), default)` is valid only as a terminal or inside `get(...)`.
                        outer = parent_map.get(id(cur))
                        if outer is not None:
                            if not (isinstance(outer, ast.Call) and isinstance(outer.func, ast.Name)
                                    and outer.func.id == "get" and outer.args and outer.args[0] is cur):
                                return False
                    elif cname in {"last", "head", "tail", "slice", "take", "drop",
                                   "sample", "limit", "min_by", "max_by", "nth", "item"}:
                        return False
                if cur is node:
                    break
                cur = parent_map.get(id(cur))
        return seen_valid

    @staticmethod
    def _listing_scalar_values(listing: list[Any]) -> list[str]:
        out: list[str] = []

        def walk(val: Any) -> None:
            if isinstance(val, dict):
                for child in val.values():
                    walk(child)
            elif isinstance(val, (list, tuple)):
                for child in val:
                    walk(child)
            elif isinstance(val, (str, int, float)) and not isinstance(val, bool):
                text = str(val).strip()
                if text:
                    out.append(text)

        for row in listing:
            walk(row)
        return out

    @staticmethod
    def _listing_scalar_match_values(value: str) -> list[str]:
        """Raw scalar plus its raw/decoded terminal path filename for URL-like listing values."""
        out: list[str] = []

        def add(text: str) -> None:
            text = text.strip()
            if text and text not in out:
                out.append(text)

        raw = value.strip()
        add(raw)
        parsed = urlparse(raw)
        path = parsed.path if parsed.scheme or parsed.netloc else raw.split("#", 1)[0].split("?", 1)[0]
        terminal = path.rstrip("/").rsplit("/", 1)[-1]
        add(terminal)
        add(unquote(terminal))
        return out

    @classmethod
    def _listing_match_scalars(cls, listing: list[Any]) -> list[str]:
        return [
            variant.casefold()
            for val in cls._listing_scalar_values(listing)
            for variant in cls._listing_scalar_match_values(val)
        ]

    @classmethod
    def _literal_absent_in_listing(cls, literal: str, listing: list[Any]) -> bool:
        want = literal.strip().casefold()
        if not want:
            return False
        return all(val != want for val in cls._listing_match_scalars(listing))

    @classmethod
    def _target_absent_in_listing(cls, target: dict[str, Any], listing: list[Any]) -> bool:
        """Confirm a versioned or named target does not actually appear in the verified receipt listing."""
        scalars = cls._listing_match_scalars(listing)
        ver = str(target.get("version_key") or "").strip().casefold()
        if ver:
            # Major/prefix versions like "8" match "8", "v8", "8.1", and "8.1.2" (not "18" or "80").
            ver_re = re.compile(r"(?<![\w.])v?" + re.escape(ver) + r"(?:\.\d+)*(?![\w.])")
            return not any(ver_re.search(val) for val in scalars)
        label = str(target.get("label") or target.get("entity") or "").strip().casefold()
        if not label:
            return False
        if re.search(r"[\d._/-]", label):
            token_re = re.compile(r"(?<![\w.-])" + re.escape(label) + r"(?!(?:[\w-]|\.\w))")
            return not any(token_re.search(val) for val in scalars)
        return all(val != label for val in scalars)

    def _excluded_goal_paths(self) -> set[str]:
        paths: set[str] = set()
        for receipt in self.receipts:
            if isinstance(receipt, dict) and isinstance(receipt.get("final_url"), str):
                p = (urlparse(receipt["final_url"]).path or "").strip("/").casefold()
                if p:
                    paths.add(p)
        for trace in self.traces:
            action = trace.action if isinstance(trace.action, dict) else {}
            if isinstance(action.get("start_url"), str):
                p = (urlparse(action["start_url"]).path or "").strip("/").casefold()
                if p:
                    paths.add(p)
        return paths

    def _excluded_goal_hosts(self) -> set[str]:
        hosts: set[str] = set()
        for receipt in self.receipts:
            if not isinstance(receipt, dict):
                continue
            for candidate in (receipt.get("site"), normalize_host(receipt.get("final_url"))):
                if isinstance(candidate, str) and candidate.strip():
                    hosts.add(candidate.strip().casefold())
        for trace in self.traces:
            if trace.host:
                hosts.add(str(trace.host).strip().casefold())
            action = trace.action if isinstance(trace.action, dict) else {}
            for candidate in (action.get("site"), normalize_host(action.get("start_url"))):
                if isinstance(candidate, str) and candidate.strip():
                    hosts.add(candidate.strip().casefold())
        for m in re.finditer(r"\b(?:on|at|from)\s+([a-z0-9-]+(?:\.[a-z0-9-]+)+)\b", self._goal_text or "", re.I):
            hosts.add(m.group(1).casefold())
        for m in re.finditer(r"https?://([a-z0-9.-]+)", self._goal_text or "", re.I):
            hosts.add(m.group(1).casefold())
        return hosts

    @staticmethod
    def _legacy_goal_absence_target(literal: str, *, span: tuple[int, int] | None = None) -> dict[str, Any] | None:
        normalized = _normalized_alnum_phrase(literal)
        if not normalized:
            return None
        text = literal.strip()
        return {
            "key": normalized,
            "label": text,
            "entity": text,
            "entity_key": normalized,
            "version_key": None,
            "span": span,
            "hosts": set(),
        }

    def _legacy_goal_literal_candidates(self, node: ast.AST, goal_lower: str,
                                        inputs: dict[str, Any], raw_inputs: dict[str, Any]) -> list[dict[str, Any]]:
        """Exact goal literals available to one output expression, including constant input operands."""
        candidates: list[dict[str, Any]] = []
        seen: set[str] = set()
        excluded_hosts = self._excluded_goal_hosts()
        excluded_paths = self._excluded_goal_paths()

        def add(value: Any) -> None:
            if not isinstance(value, str) or not self._goal_literal_present(
                value, goal_lower, excluded_hosts=excluded_hosts, excluded_paths=excluded_paths
            ):
                return
            target = self._legacy_goal_absence_target(value.strip())
            if target is None or target["key"] in seen:
                return
            seen.add(target["key"])
            candidates.append(target)

        for child in ast.walk(node):
            if isinstance(child, ast.Constant):
                add(child.value)
        for name in _ast_input_names(node):
            if self._input_is_planner_constant(raw_inputs, name):
                add(inputs.get(name))
        return candidates

    def _legacy_membership_filter_proof(self, node: ast.AST, goal_lower: str,
                                        inputs: dict[str, Any], raw_inputs: dict[str, Any]) -> tuple[str, set[str]] | None:
        """(literal, collection inputs) when this exact node is a presence-polarity goal-literal membership test."""
        for target in self._legacy_goal_literal_candidates(node, goal_lower, inputs, raw_inputs):
            proof = self._membership_polarity(node, target, inputs, raw_inputs)
            if proof is not None and proof[0] == "presence":
                return str(target["entity"]), proof[1]
        return None

    def _compute_membership_absence_grounded(self, sources: frozenset[str] | set[str] | None) -> bool:
        """True when a cited compute's own false field proves absence from a complete verified leaf listing."""
        trace_by_id = {trace.action_id: trace for trace in self.traces}
        goal_lower = str(self._goal_text or "").casefold()
        if not goal_lower:
            return False
        for source in sources or ():
            rec = self.values.get(str(source)) or {}
            if rec.get("type") != "compute" or rec.get("status") != "ok":
                continue
            output = rec.get("output")
            false_paths = self._false_flag_paths(output)
            if not false_paths:
                continue
            compute_trace = trace_by_id.get(str(source))
            compute_action = (compute_trace.action if compute_trace is not None and isinstance(compute_trace.action, dict)
                              else {})
            expr = str(compute_action.get("expression") or "")
            raw_inputs = compute_action.get("inputs") if isinstance(compute_action.get("inputs"), dict) else {}
            try:
                inputs = self._resolve_refs(raw_inputs)
            except ResolutionError:
                continue
            if not isinstance(inputs, dict):
                continue
            try:
                tree = parse_compute_expression(expr)
            except (SyntaxError, ValueError):
                continue
            for false_path in false_paths:
                # Grounding is per output path: an unrelated planner literal in a sibling field
                # neither proves nor poisons this exact false membership field.
                scoped_shape = _origin_shape_at(rec.get("origin_shape"), list(false_path))
                origin_paths = self._flatten_origin_shape(scoped_shape)
                if not origin_paths:
                    continue
                output_node = _ast_output_node_at_path(tree.body, false_path)
                if output_node is None:
                    continue
                matched = self._legacy_membership_filter_proof(output_node, goal_lower, inputs, raw_inputs)
                if matched is None:
                    continue
                tested_literal, filter_inputs = matched
                for origin in origin_paths:
                    root = self._canonical_origin_path(origin).split(".", 1)[0]
                    if not self._filter_inputs_include_root(raw_inputs, filter_inputs, root):
                        continue
                    leaf_trace = trace_by_id.get(root)
                    if leaf_trace is None or leaf_trace.action_type not in LEAF_ACTION_TYPES or leaf_trace.status != "ok":
                        continue
                    receipt = leaf_trace.receipt if isinstance(leaf_trace.receipt, dict) else {}
                    leaf_action = leaf_trace.action if isinstance(leaf_trace.action, dict) else {}
                    listing = receipt.get("output")
                    if (self._leaf_covers_full_listing(leaf_action, receipt)
                            and isinstance(listing, list)
                            and self._full_listing_input_names(
                                output_node, filter_inputs, raw_inputs, root, listing, inputs)
                            and self._literal_absent_in_listing(tested_literal, listing)):
                        return True
        return False

    def _untargeted_absence_evidence(self, sources: frozenset[str] | set[str] | None) -> bool:
        """Legacy verified-absence verdict when the goal exposes no parseable distinct target."""
        for _action, receipt in self._cited_leaf_evidence(sources):
            output = receipt.get("output")
            evidence = dict(receipt.get("evidence") or {}) if isinstance(receipt.get("evidence"), dict) else {}
            raw_contract = receipt.get("raw_contract") if isinstance(receipt.get("raw_contract"), dict) else {}
            if isinstance(raw_contract.get("evidence"), dict):
                evidence.update(raw_contract["evidence"])
            if self._verified_absence_output(output, str(receipt.get("status") or ""), evidence):
                return True
        return self._compute_membership_absence_grounded(sources)

    def _literal_absence_allowed(self, path: str, sources: frozenset[str] | set[str] | None = None) -> bool:
        targets, covered = self._absence_target_coverage(sources)
        if not targets:
            return self._untargeted_absence_evidence(sources)
        key = self._target_key_for_result_path(path, targets)
        return bool(key and key in covered)

    def _literal_false_allowed(self, path: str, sources: frozenset[str] | set[str] | None = None) -> bool:
        return self._false_flag_key(path) and self._literal_absence_allowed(path, sources)

    def _cited_receipt_supports_absence_note(self, sources: frozenset[str] | set[str] | None) -> bool:
        """Whether a cited verified receipt explicitly carries successful/absence execution evidence."""
        for _action, receipt in self._cited_leaf_evidence(sources):
            if receipt.get("ok") is True:
                return True
            containers = [receipt]
            evidence = receipt.get("evidence") if isinstance(receipt.get("evidence"), dict) else None
            raw_contract = receipt.get("raw_contract") if isinstance(receipt.get("raw_contract"), dict) else None
            if evidence is not None:
                containers.append(evidence)
            if raw_contract is not None:
                containers.append(raw_contract)
                raw_evidence = raw_contract.get("evidence")
                if isinstance(raw_evidence, dict):
                    containers.append(raw_evidence)
            for container in containers:
                if container.get("verified_empty_results") is True or container.get("empty_results_verified") is True:
                    return True
                verified_absence = container.get("verified_absence")
                if verified_absence is True or (isinstance(verified_absence, dict) and bool(verified_absence)):
                    return True
        return False

    @staticmethod
    def _absence_note_number_tokens(text: str) -> set[str]:
        return set(_ABSENCE_NOTE_NUMBER_RE.findall(text))

    @staticmethod
    def _decimal_number_values(tokens: set[str]) -> set[Decimal]:
        values: set[Decimal] = set()
        for token in tokens:
            if token.count(".") > 1:
                continue
            try:
                values.add(Decimal(token))
            except InvalidOperation:
                continue
        return values

    def _verified_receipt_numeric_corpus(self, sources: frozenset[str] | set[str] | None) -> str:
        """Goal plus cited verified page/output text used to validate numeric absence-note claims."""
        parts = [str(self._goal_text or "")]
        for _action, receipt in self._cited_leaf_evidence(sources):
            values = [
                receipt.get("output"),
                receipt.get("final_url"),
                receipt.get("final_title"),
                receipt.get("page_excerpt"),
                receipt.get("page_text_excerpt"),
                receipt.get("verifier_quote"),
                receipt.get("evidence"),
            ]
            raw_contract = receipt.get("raw_contract") if isinstance(receipt.get("raw_contract"), dict) else {}
            values.extend((
                raw_contract.get("output"),
                raw_contract.get("final_url"),
                raw_contract.get("final_text"),
                raw_contract.get("evidence"),
            ))
            for value in values:
                if value is None or value == "":
                    continue
                try:
                    text = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
                except (TypeError, ValueError):
                    text = str(value)
                parts.append(text)
        return "\n".join(parts)

    def _absence_note_numbers_grounded(self, note: str, corpus: str) -> bool:
        note_tokens = self._absence_note_number_tokens(note)
        if not note_tokens:
            return True
        source_tokens = self._absence_note_number_tokens(corpus)
        source_values = self._decimal_number_values(source_tokens)
        for token in note_tokens:
            if token in source_tokens:
                continue
            if token.count(".") <= 1:
                try:
                    if Decimal(token) in source_values:
                        continue
                except InvalidOperation:
                    pass
            return False
        return True

    def _absence_note_value_allowed(self, value: Any, numeric_corpus: str) -> bool:
        if not isinstance(value, str):
            return False
        # Validate length and pure ASCII on the original returned value before normalizing whitespace.
        if not value or len(value) > _ABSENCE_NOTE_MAX_CHARS or not value.isascii():
            return False
        text = " ".join(value.strip().split())
        if not text:
            return False
        if _ABSENCE_NOTE_NEGATED_ABSENCE_RE.search(text):
            return False
        if not self._absence_note_numbers_grounded(text, numeric_corpus):
            return False
        # Path A: exact quoted absence label requested verbatim in the user's goal prompt.
        goal_quotes = {
            " ".join(m.group(1).strip().split()).casefold()
            for m in _ABSENCE_NOTE_GOAL_QUOTED_RE.finditer(str(self._goal_text or ""))
        }
        if text.casefold() in goal_quotes and _ABSENCE_NOTE_PHRASE_RE.search(text):
            return True
        # Path B: strict single-clause canonical absence grammar with every non-grammar identifier grounded
        # against complete source identifier tokens (never substring matching).
        if not _ABSENCE_NOTE_GRAMMAR_RE.fullmatch(text):
            return False
        corpus_tokens = {
            tok.strip(".").casefold()
            for tok in re.findall(r"[A-Za-z0-9_./-]+", numeric_corpus)
            if tok.strip(".")
        }
        for raw_token in re.findall(r"[A-Za-z0-9_./-]+", text.rstrip(".")):
            token = raw_token.strip(".")
            if not token or token.isdigit():
                continue
            low = token.casefold()
            if low in {
                "checked", "inspected", "searched", "row", "rows", "entry", "entries", "file", "files",
                "item", "items", "record", "records", "result", "results", "the", "archive", "target",
                "package", "release", "is", "was", "absent", "not", "found", "present", "listed", "missing",
                "does", "exist", "unavailable", "no", "matching", "matches", "zero", "none", "in", "on",
                "directory", "listing", "index", "page",
            }:
                continue
            if low not in corpus_tokens:
                return False
        return True

    def _result_value_reference_roots(self, value: Any) -> set[str]:
        roots: set[str] = set()
        token = self._reference_token(value)
        if token is not None:
            parts = token.strip().lstrip("@").split(".")
            if parts and parts[0]:
                roots.add(parts[0])
        if isinstance(value, dict):
            for child in value.values():
                roots.update(self._result_value_reference_roots(child))
        elif isinstance(value, (list, tuple)):
            for child in value:
                roots.update(self._result_value_reference_roots(child))
        return roots

    def _other_absence_field_grounded(self, planner_result: dict[str, Any],
                                      sources: frozenset[str] | set[str] | None) -> bool:
        """Whether a non-note sibling field is structurally grounded through a cited action."""
        source_ids = {str(source) for source in sources or ()}
        if not source_ids:
            return False
        for key, child in planner_result.items():
            if key == "found" or key in _ABSENCE_NOTE_KEYS:
                continue
            kind, _bad = self._provenance_detail(
                child,
                f"$.{key}",
                finish_sources=sources,
                allow_absence_literals=False,
            )
            if kind == "grounded" and self._result_value_reference_roots(child) & source_ids:
                return True
        return False

    def _verified_absence_note_paths(self, planner_result: Any, resolved_result: Any,
                                     sources: frozenset[str] | set[str] | None) -> set[tuple[str | int, ...]]:
        """Top-level typed tuple paths of narrowly constrained absence notes in a verified negative-control result."""
        if not isinstance(planner_result, dict) or not isinstance(resolved_result, dict):
            return set()
        if resolved_result.get("found") is not False:
            return set()
        if not (
            self._cited_receipt_supports_absence_note(sources)
            or self._other_absence_field_grounded(planner_result, sources)
        ):
            return set()
        numeric_corpus = self._verified_receipt_numeric_corpus(sources)
        paths: set[tuple[str | int, ...]] = set()
        for key in planner_result:
            if not isinstance(key, str) or key not in resolved_result:
                continue
            if key in _ABSENCE_NOTE_KEYS and self._absence_note_value_allowed(
                resolved_result.get(key), numeric_corpus
            ):
                paths.add(("$", key))
        return paths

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
                # "release_rows": a goal-named head plus a structural tail names the same subject as its head.
                tokens = _subject_key_tokens(part)
                if (len(tokens) >= 2 and tokens[-1] in _SUBJECT_STRUCTURAL_KEYS
                        and _subject_key_in_text("_".join(tokens[:-1]), self._goal_text)):
                    continue
                # "runway_lengths_feet" for a goal about runway lengths in feet: a goal-named head whose every
                # other word is also goal wording (or structural) is an attribute container of that subject.
                if (len(tokens) >= 2 and tokens[0] not in _SUBJECT_STRUCTURAL_KEYS
                        and _subject_key_in_text(tokens[0], self._goal_text)
                        and all(t in _SUBJECT_STRUCTURAL_KEYS or t in _SUBJECT_ATTRIBUTE_WORDS
                                or _subject_key_in_text(t, self._goal_text) for t in tokens[1:])):
                    continue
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

    @staticmethod
    def _finish_path_text(path_tuple: tuple[str | int, ...]) -> str:
        out = "$"
        for part in path_tuple[1:]:
            out += f"[{part}]" if isinstance(part, int) else f".{part}"
        return out

    def _reference_absence_null_container_valid(self, token: str, sources: frozenset[str] | set[str]) -> bool:
        """Whether every tagged null inside a referenced compute container is absence-backed."""
        try:
            value = self._resolve_reference(token)
        except ResolutionError:
            return False
        shape = self._reference_provenance_shape(token)

        has_absence_null = False

        def walk(value_node: Any, shape_node: Any, path: str) -> bool:
            nonlocal has_absence_null
            if value_node is None or shape_node == "absence_null":
                return False  # a bare or list-element null is valid only inside an enclosing false-flagged object
            if isinstance(value_node, dict):
                if not value_node:
                    return _shape_grounded(shape_node)
                is_dict_shape = isinstance(shape_node, dict)
                has_grounded_false = any(
                    child is False and self._false_flag_key(str(key))
                    and _shape_grounded(_shape_at(shape_node, [str(key)]) if is_dict_shape else shape_node)
                    for key, child in value_node.items()
                )
                for key, child in value_node.items():
                    child_shape = _shape_at(shape_node, [str(key)]) if is_dict_shape else shape_node
                    child_path = f"{path}.{key}" if path != "$" else f"$.{key}"
                    if child is None or child_shape == "absence_null":
                        has_absence_null = True
                        if not has_grounded_false or not self._literal_absence_allowed(child_path, sources):
                            return False
                    elif isinstance(child, dict) or isinstance(child, (list, tuple)):
                        if not walk(child, child_shape, child_path):
                            return False
                    elif not _shape_grounded(child_shape):
                        return False
                return True
            if isinstance(value_node, (list, tuple)):
                if not value_node:
                    return _shape_grounded(shape_node)
                is_list_shape = isinstance(shape_node, list)
                for index, child in enumerate(value_node):
                    if is_list_shape and index >= len(shape_node):
                        return False
                    child_shape = shape_node[index] if is_list_shape else shape_node
                    if not walk(child, child_shape, f"{path}[{index}]"):
                        return False
                return True
            return _shape_grounded(shape_node)

        return walk(value, shape, "$") and has_absence_null

    def _validated_absence_null_paths(self, planner_result: Any, resolved_result: Any,
                                      sources: frozenset[str] | set[str]) -> set[tuple[str | int, ...]]:
        """Null answer holes backed by a matching grounded false presence flag and target coverage."""
        allowed: set[tuple[str | int, ...]] = set()

        def false_flag_origins(raw_obj: dict[str, Any], resolved_obj: dict[str, Any],
                               obj_path: tuple[str | int, ...]) -> tuple[list[set[str]], bool]:
            origins_out: list[set[str]] = []
            literal_false_allowed = False
            for key, raw_flag in raw_obj.items():
                if resolved_obj.get(key) is not False or not self._false_flag_key(str(key)):
                    continue
                token = self._reference_token(raw_flag)
                if token is None:
                    flag_path = self._finish_path_text(obj_path + (key,))
                    literal_false_allowed = literal_false_allowed or self._literal_false_allowed(flag_path, sources)
                    continue
                if not self._reference_is_grounded(token):
                    continue
                origins = self._reference_origin_paths(token)
                if origins:
                    origins_out.append(set(origins))
            return origins_out, literal_false_allowed

        def target_ok(path_tuple: tuple[str | int, ...]) -> bool:
            return self._literal_absence_allowed(self._finish_path_text(path_tuple), sources)

        def walk(raw_node: Any, resolved_node: Any, path_tuple: tuple[str | int, ...]) -> None:
            if isinstance(raw_node, dict) and isinstance(resolved_node, dict):
                flag_origins, literal_false_allowed = false_flag_origins(raw_node, resolved_node, path_tuple)
                false_flag_valid = bool(flag_origins) or literal_false_allowed
                for key, raw_child in raw_node.items():
                    if resolved_node.get(key) is not None or not false_flag_valid or not target_ok(path_tuple + (key,)):
                        continue
                    token = self._reference_token(raw_child)
                    if token is not None:
                        is_absence_null = self._reference_is_absence_null(token)
                        is_grounded_null = self._reference_is_grounded(token)
                        if not is_absence_null and not is_grounded_null:
                            continue
                        if is_absence_null and not literal_false_allowed:
                            null_origins = self._reference_origin_paths(token)
                            if null_origins is None or set(null_origins) not in flag_origins:
                                continue
                    elif raw_child is not None:
                        continue
                    # A literal null has no origins of its own; it may inherit only in this tightly
                    # scoped false-flag context. A compute absence_null must itself carry the same origins.
                    allowed.add(path_tuple + (key,))
                for key, raw_child in raw_node.items():
                    walk(raw_child, resolved_node.get(key), path_tuple + (key,))
            elif isinstance(raw_node, (list, tuple)) and isinstance(resolved_node, (list, tuple)):
                for index, raw_child in enumerate(raw_node):
                    if index < len(resolved_node):
                        walk(raw_child, resolved_node[index], path_tuple + (index,))

        walk(planner_result, resolved_result, ("$",))
        return allowed

    def _provenance_detail(self, value: Any, path: str = "$",
                           finish_sources: frozenset[str] | set[str] | None = None,
                           allow_absence_literals: bool = True,
                           absence_note_paths: set[tuple[str | int, ...]] | None = None,
                           path_tuple: tuple[str | int, ...] = ("$",),
                           absence_null_paths: set[tuple[str | int, ...]] | None = None,
                           allow_intermediate_null: bool = False) -> tuple[str, list[str]]:
        """Classify a planner JSON value as grounded, constant, mixed, or unsupported.

        Only structural references count. A copied literal is never provenance, even if it happens
        to match page evidence. Dict keys are request shape/labels and are not treated as values.
        """
        if absence_note_paths and path_tuple in absence_note_paths:
            return "grounded", []
        token = self._reference_token(value)
        if token is not None:
            def _contains_none(node: Any) -> bool:
                if node is None:
                    return True
                if isinstance(node, dict):
                    return any(_contains_none(v) for v in node.values())
                if isinstance(node, (list, tuple)):
                    return any(_contains_none(v) for v in node)
                return False

            try:
                resolved_ref = self._resolve_reference(token)
                reference_has_null = _contains_none(resolved_ref)
            except ResolutionError:
                reference_has_null = False
            if (allow_intermediate_null or not reference_has_null) and self._reference_is_grounded(token):
                return "grounded", []
            if (absence_null_paths and path_tuple in absence_null_paths
                    and (self._reference_is_absence_null(token) or self._reference_is_grounded(token))):
                return "grounded", []
            if self._reference_absence_null_container_valid(token, finish_sources or set()):
                return "grounded", []
            return "unsupported", [path]
        if isinstance(value, dict):
            if not value:
                return "constant", [path]
            kinds: list[str] = []
            bad: list[str] = []
            for key, child in value.items():
                kind, child_bad = self._provenance_detail(
                    child, f"{path}.{key}", finish_sources, allow_absence_literals,
                    absence_note_paths, path_tuple + (key,), absence_null_paths)
                kinds.append(kind)
                bad.extend(child_bad)
        elif isinstance(value, (list, tuple)):
            if not value:
                return "constant", [path]
            kinds = []
            bad = []
            for i, child in enumerate(value):
                kind, child_bad = self._provenance_detail(
                    child, f"{path}[{i}]", finish_sources, allow_absence_literals,
                    absence_note_paths, path_tuple + (i,), absence_null_paths)
                kinds.append(kind)
                bad.extend(child_bad)
        else:
            if (value is None and allow_absence_literals and absence_null_paths
                    and path_tuple in absence_null_paths):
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
        return CompassEngine._flatten_origin_shape(self._reference_origin_shape(token))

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

    def _planner_input_provenance_shape(self, value: Any) -> Any:
        """Provenance shape of a planner-supplied compute input, preserving container structure."""
        token = self._reference_token(value)
        if token is not None:
            shape = self._reference_provenance_shape(token)
            if shape is not None:
                return shape
            return "G" if self._reference_is_grounded(token) else "U"
        if isinstance(value, dict):
            return {str(key): self._planner_input_provenance_shape(child) for key, child in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._planner_input_provenance_shape(child) for child in value]
        return "C"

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

    def _expression_origin_shape(self, node: ast.AST, origins: dict[str, Any], inputs: dict[str, Any],
                                 choice_validator: Any = None) -> Any:
        evaluator = _OriginEvaluator(origins, inputs, inherit_grounded_constants=True)

        def goal_choice_inherits_origins(choice_node: ast.AST) -> bool:
            if _dict_dispatch_parts(choice_node) is not None:
                try:
                    return bool(choice_validator(choice_node)) if choice_validator is not None else False
                except Exception:  # noqa: BLE001 - dispatch evidence fails closed
                    return False
            if not isinstance(choice_node, ast.IfExp):
                return False
            terminal, guards, resolved = evaluator._selected_conditional_terminal(choice_node)
            if not resolved or terminal is None or not isinstance(terminal, ast.Constant):
                return False
            if not _goal_verbatim_choice_label(terminal.value, self._goal_text):
                return False
            guard_shapes = [evaluator.shape(guard) for guard in guards]
            return bool(guard_shapes) and all(_origin_shape_state(shape) == "G" for shape in guard_shapes)

        evaluator.label_if_validator = goal_choice_inherits_origins
        return evaluator.shape(node)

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

    @staticmethod
    def _version_identity_texts(record: dict[str, Any]) -> set[str]:
        """Identity spellings plus release-identity fields (version/release/tag/branch) of one record."""
        out = CompassEngine._identity_texts(record)
        for key in ("version", "release", "tag", "branch"):
            value = record.get(key)
            if isinstance(value, (str, int, float)) and not isinstance(value, bool) and str(value):
                out.add(str(value))
        return out

    def _origin_evidence_text_for_paths(self, paths: frozenset[str] | set[str]) -> str:
        """Captured page text for the leaf roots behind origin paths (never the model's answer).

        Compute provenance uses this only to validate site-declared normalization legends such as
        ``P = Partial``.  Verifier quotes and answer text are deliberately excluded.
        """
        roots = set()
        for path in paths:
            if isinstance(path, str) and path:
                roots.add(self._canonical_origin_path(path).split(".", 1)[0])
        if not roots:
            return ""
        texts: list[str] = []
        seen: set[str] = set()

        def add(text: Any) -> None:
            if not isinstance(text, str) or not text.strip() or len(texts) >= 12:
                return
            clipped = text[:60000]
            if clipped not in seen:
                seen.add(clipped)
                texts.append(clipped)

        for trace in self.traces:
            if trace.action_id not in roots or not isinstance(trace.receipt, dict):
                continue
            receipt = trace.receipt
            add(self._raw_final_texts.get(id(receipt)))
            add(receipt.get("_raw_final_text"))
            add(receipt.get("page_text_excerpt"))
            add(receipt.get("page_excerpt"))
            add(receipt.get("final_text"))
            raw_contract = receipt.get("raw_contract") if isinstance(receipt.get("raw_contract"), dict) else {}
            add(raw_contract.get("final_text"))
            evidence = receipt.get("evidence") if isinstance(receipt.get("evidence"), dict) else {}
            add(evidence.get("page_excerpt"))
            entries = evidence.get("evidence")
            if isinstance(entries, list):
                for entry in entries[:80]:
                    if isinstance(entry, dict) and entry.get("label") == "page excerpt":
                        add(entry.get("quote"))
        return '\n'.join(texts)[:180000]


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
        series = _version_series_core(label)
        if series is not None and peer_paths is not None:
            # "3.5_series" binds to an operand whose every source row is a 3.5.x release, when no peer row is,
            # and no other contestant series also claims those rows.
            other_series = [s for s in (_version_series_core(c) for c in (contestant_labels or ()) if c != label)
                            if s is not None]

            def version_ids(path_set: Any) -> list[set[str]] | None:
                out: list[set[str]] = []
                for path in {self._canonical_origin_path(p) for p in path_set if isinstance(p, str) and p}:
                    chain = self._origin_value_chain(path)
                    if chain is None:
                        return None
                    ids: set[str] = set()
                    for record in chain[0]:
                        ids.update(self._version_identity_texts(record))
                    out.append(ids)
                return out

            own_versions = version_ids(canonical_paths)
            peer_labels = version_ids(peer_paths)
            if (own_versions and peer_labels
                    and all(any(_version_in_series(i, series) for i in ids)
                            and not any(_version_in_series(i, other) for i in ids for other in other_series)
                            for ids in own_versions)
                    and not any(_version_in_series(i, series) for ids in peer_labels for i in ids)):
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
        # The page's own title is site-written evidence ("Norway at the 1948 Winter Olympics" for /NOR/).
        page_title = ""
        if trace is not None and isinstance(getattr(trace, "receipt", None), dict):
            page_title = str(trace.receipt.get("final_title") or "")[:300]
        if contestants:
            # Task/URL/title context is evidence only for a single-entity receipt.  If the leaf text
            # names both contestants, a bare aggregate could just as easily have come from either
            # entity; overlapping nested labels count only their most specific phrase (so a
            # "Black Tea" page is not also evidence for a separate "Tea" contestant).
            matched = (_specific_label_matches(contestants, task)
                       | _specific_label_matches(contestants, url_path)
                       | _specific_label_matches(contestants, page_title))
            if matched:
                return label in matched and len(matched) == 1
            if peer_paths is None:
                return False
            peer_contexts = []
            for peer_root in peer_roots:
                peer_trace = next((t for t in self.traces if t.action_id == peer_root), None)
                if peer_trace is None or not isinstance(peer_trace.action, dict):
                    return False
                peer_receipt = peer_trace.receipt if isinstance(getattr(peer_trace, "receipt", None), dict) else {}
                peer_contexts.append(_label_word_set(
                    f"{peer_trace.action.get('task') or ''} {peer_trace.action.get('start_url') or ''} "
                    f"{str(peer_receipt.get('final_title') or '')[:300]}"))
            return _distinctive_label_words_bind(
                label, contestants, _label_word_set(f"{task} {start_url} {page_title}"), peer_contexts)
        return bool(_label_core_spans(label, task) or _label_core_spans(label, url_path))

    @staticmethod
    def _repair_grounded_absence_none_provenance(value: Any, provenance: Any, origin_shape: Any) -> tuple[Any, Any]:
        """Treat absence-schema ``None`` siblings of a grounded false presence flag as absence evidence.

        The null itself carries no positive fact; the grounded false membership bit is what gives those
        schema fields evidentiary meaning.  Target-specific absence validation still runs separately at finish.
        """
        if not isinstance(value, dict) or not isinstance(provenance, dict):
            return provenance, origin_shape
        repaired_provenance = copy.deepcopy(provenance)
        repaired_origins = copy.deepcopy(origin_shape) if isinstance(origin_shape, dict) else origin_shape

        def repair_dict(value_node: dict[str, Any], provenance_node: dict[str, Any], origins_node: Any) -> None:
            false_flag_key = None
            for key, child in value_node.items():
                if child is not False:
                    continue
                tokens = {part for part in re.split(r"[^a-z0-9]+", str(key).casefold()) if part}
                if not tokens & {"found", "exists", "present"}:
                    continue
                if _shape_grounded(_shape_at(provenance_node, [str(key)])):
                    false_flag_key = key
                    break
            if false_flag_key is not None:
                flag_origins = origins_node.get(false_flag_key) if isinstance(origins_node, dict) else None
                for key, child in value_node.items():
                    if key == false_flag_key or child is not None:
                        continue
                    # A None is absence-shaped even when the lookup that produced it was itself
                    # grounded: a missing ``first(where(...))``/``.get`` result is never positive
                    # evidence and must pass the same enclosing false-flag/target checks as a literal null.
                    provenance_node[key] = "absence_null"
                    if isinstance(origins_node, dict) and key in origins_node and flag_origins is not None:
                        origins_node[key] = copy.deepcopy(flag_origins)
            for key, child in value_node.items():
                child_provenance = provenance_node.get(key)
                child_origins = origins_node.get(key) if isinstance(origins_node, dict) else None
                if isinstance(child, dict) and isinstance(child_provenance, dict):
                    repair_dict(child, child_provenance, child_origins)

        repair_dict(value, repaired_provenance, repaired_origins)
        return repaired_provenance, repaired_origins

    def _compute_provenance(self, action: CompassAction, resolved_inputs: dict[str, Any],
                            output_value: Any = None) -> Any:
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
        names: dict[str, Any] = {}
        origins: dict[str, Any] = {}
        for name, raw_value in action.inputs.items():
            # Finish-time false absence exceptions are answer-shape allowances, not evidence.
            # Unsupported reference leaves stay U here; a value-aware expression may still avoid them,
            # while using one taints exactly the result paths it affects.
            names[name] = self._planner_input_provenance_shape(raw_value)
            origins[name] = self._planner_input_origin_shape(raw_value)
        try:
            tree = parse_compute_expression(action.expression or "")
            container_inputs = frozenset(
                name for name, raw_val in action.inputs.items() if isinstance(raw_val, (list, dict))
            )
            evaluator = _CompassProvenanceEvaluator(
                names, resolved_inputs, goal_text=self._goal_text, input_origins=origins,
                label_binding=self._origin_label_bound, origin_canonicalizer=self._canonical_origin_path,
                container_inputs=container_inputs,
                evidence_text_for_paths=self._origin_evidence_text_for_paths,
            )
            provenance = evaluator.shape(tree)
            origin_shape = self._expression_origin_shape(tree, origins, resolved_inputs, evaluator._valid_grounded_choice)
            return self._repair_grounded_absence_none_provenance(output_value, provenance, origin_shape)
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
        user_action_blocked, user_action_reason = self._all_attempts_user_action_blocked()
        if externally_blocked and status == "abstained":
            result = None
            merged_metadata["external"] = True
            merged_metadata["external_reason"] = external_reason or "external"
            merged_metadata["blocked_hosts"] = self._blocked_hosts_bounded()
            merged_metadata["user_action_required"] = bool(user_action_blocked)
            if user_action_blocked:
                merged_metadata["user_action_reason"] = user_action_reason or external_reason or "user action required"
        elif user_action_blocked and status == "abstained":
            result = None
            merged_metadata["user_action_required"] = True
            merged_metadata["user_action_reason"] = user_action_reason or "user action required"
            merged_metadata["external_reason"] = user_action_reason or "user action required"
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
        if self._abstain_audit_metadata is not None:
            merged_metadata["abstain_audit"] = copy.deepcopy(self._abstain_audit_metadata)
        merged_metadata["diagnostics"] = {
            "finish_repairs_used": int(self._finish_repair_attempts),
            "readonly_retries_used": int(self._readonly_retries_used),
            "planner_retries_used": int(self._planner_retries_used),
            "planner_calls_physical": int(self._planner_attempts),
            "planner_attempts": int(self._planner_attempts),
            "blocked_hosts": self._blocked_hosts_bounded(),
            "classes": dict(sorted(self._diagnostic_counts.items())),
        }
        self._maybe_save_partial_leaf_specs()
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
           max_parallel: int = DEFAULT_MAX_PARALLEL, metadata: dict | None = None,
           granted_hosts: list[str] | None = None, granted_auth_states: list[str] | None = None,
           plan_reuse: bool | None = None, approved_commit_count: int | None = None,
           max_finish_repairs: int | None = None, max_abstain_audits: int | None = None) -> CompassResult:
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
        if max_abstain_audits is not None:
            updates["max_abstain_audits"] = max_abstain_audits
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
            max_abstain_audits=1 if max_abstain_audits is None else max_abstain_audits,
        )
    engine = CompassEngine(compass_model=compass_model, triager_model=triager_model, leaf_model=leaf_model,
                           complete=complete, solve_step=solve_step, registry=registry,
                           commit_approved=spec.commit_approved, max_parallel=max_parallel)
    return engine.run(spec)


run = triage
TriagerEngine = CompassEngine
