"""Reusable per-site parameterised skills for the code pilot.

A cold solve writes a parameterised ``solve(web, params)`` skill alongside ``PARAMS`` and ``PARAM_HINTS``.
On a later question (exact repeat, reworded, or sibling target on the same site):
- Exact repeats still replay with zero model calls when an exact-goal pointer exists.
- Otherwise, relevant site skills are retrieved (by host or site/title aliases) and ONE cheap, strict-schema
  router call decides whether a saved skill fits with high confidence, fills its ``params``, and specifies any
  key remapping or output format rules.
- If the router is not confident, or any live assertion, page check, grounding check, or entity-leak check fails,
  the pilot falls back cleanly to the cold path. Never guess.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .pageweb import Page, squash

SKILL_VERSION = 2

_STOPWORDS = frozenset({
    "the", "and", "for", "with", "from", "that", "this", "into", "onto", "over", "under", "about", "using",
    "open", "page", "pages", "site", "website", "return", "json", "keys", "key", "only", "exact", "exactly",
    "report", "give", "find", "list", "count", "number", "string", "integer", "boolean", "text", "shown",
    "table", "rows", "row", "section", "heading", "title", "name", "names", "value", "values", "first",
    "second", "last", "final", "full", "main", "start", "then", "also", "both", "each", "not", "all",
    "any", "are", "was", "were", "has", "have", "its", "their", "your", "our", "you", "http", "https", "www",
    "com", "org", "net", "gov", "edu", "html", "htm", "php", "index", "home", "read", "copy", "use",
    "search", "results", "result", "entry", "entries", "data", "information", "details", "summary", "view",
})

_GENERIC_TITLE_WORDS = frozenset({
    "home", "homepage", "index", "search", "results", "page", "welcome", "official", "site", "website",
    "online", "english", "archive", "data", "overview", "summary", "details", "stats", "statistics",
})

ROUTE_SYSTEM = """Strict skill router. Decide if ONE saved site skill completely answers the new question.

Rules:
- decision="replay" ONLY if confidence="high": same site & workflow, extracts EVERY asked field (else decision="cold", list missing_fields). Never guess.
- params: list ONLY parameters whose value CHANGES from example_params (empty [] if all values stay the same, e.g. reworded same entity). Encode each value as JSON in value_json.
- key_map: list ONLY keys that must be renamed from output_keys to match the new question's asked keys (empty [] if identical).
- format_rules: list ONLY keys needing a different format than output_sample. Allowed rules: verbatim|date_iso|date_d_month_yyyy|date_month_d_yyyy|date_month_yyyy|list_str|join_comma|bare_name|wrap_library|int|float|str|bool|strip_prefix:<prefix>.
- A skill with has_params=false may ONLY replay the exact same target (reworded), NEVER a different sibling target.
- Keep reason under 8 words."""

ROUTE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["decision", "skill_id", "confidence", "params", "key_map", "format_rules", "missing_fields", "reason"],
    "properties": {
        "decision": {"type": "string", "enum": ["replay", "cold"]},
        "skill_id": {"type": "string"},
        "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
        "params": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "value_json"],
                "properties": {
                    "name": {"type": "string"},
                    "value_json": {"type": "string"},
                },
            },
        },
        "key_map": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["from_key", "to_key"],
                "properties": {
                    "from_key": {"type": "string"},
                    "to_key": {"type": "string"},
                },
            },
        },
        "format_rules": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["key", "rule"],
                "properties": {
                    "key": {"type": "string"},
                    "rule": {"type": "string"},
                },
            },
        },
        "missing_fields": {
            "type": "array",
            "items": {"type": "string"},
        },
        "reason": {"type": "string"},
    },
}


def _slug(text: str, limit: int = 36) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")
    return cleaned[:limit] or "skill"


def _tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{2,}", (text or "").lower()) if w not in _STOPWORDS}


def _domain_stems(sites: list[str] | set[str]) -> list[str]:
    stems: list[str] = []
    for s in sites:
        host = (s or "").lower().strip(".")
        if not host:
            continue
        stem = host.split(".")[0]
        if len(stem) >= 2 and stem not in stems:
            stems.append(stem)
        # Split hyphenated stems too (e.g. swi-prolog -> swi prolog, hockey-reference -> hockey reference)
        if "-" in stem:
            spaced = stem.replace("-", " ")
            if spaced not in stems:
                stems.append(spaced)
    return stems


def _extract_aliases(sites: list[str], pages: list[Page], goal: str, summary: str) -> list[str]:
    """Collect site names, domain stems, and page brand titles so prose-only reworded goals match their site."""
    aliases: list[str] = []

    def add(raw: str) -> None:
        cleaned = squash(raw).lower()
        if 2 <= len(cleaned) <= 80 and cleaned not in aliases:
            aliases.append(cleaned)

    for stem in _domain_stems(sites):
        add(stem)
    for s in sites:
        add(s)

    for page in pages:
        if page.status >= 400:
            continue
        title = squash(page.title or "")
        if not title:
            continue
        # Brand names typically sit at the end or start of title separated by |, -, :, or —
        parts = [p.strip() for p in re.split(r"\s*[|\-–—:]\s*", title) if p.strip()]
        for part in parts:
            words = _tokens(part)
            if words - _GENERIC_TITLE_WORDS and len(part) <= 60:
                add(part)
        if len(title) <= 60 and (_tokens(title) - _GENERIC_TITLE_WORDS):
            add(title)

    # Leading site phrase in goal, e.g. "On the Van Gogh Museum website", "Using Texas State Library and Archives Commission"
    for m in re.finditer(
        r"(?:on|using|at|from|in)\s+(?:the\s+)?"
        r"([A-Z][A-Za-z0-9.'’\-]+(?:\s+(?:(?:of|the|and|for)\s+)?[A-Z][A-Za-z0-9.'’\-]+){0,6})",
        goal,
    ):
        phrase = m.group(1).strip(".,;:!? ")
        if _tokens(phrase) - _GENERIC_TITLE_WORDS:
            add(phrase)
    if summary:
        for m in re.finditer(
            r"\b([A-Z][A-Za-z0-9.'’\-]+(?:\s+(?:(?:of|the|and|for)\s+)?[A-Z][A-Za-z0-9.'’\-]+){0,5})\b",
            summary,
        ):
            phrase = m.group(1).strip(".,;:!? ")
            if _tokens(phrase) - _GENERIC_TITLE_WORDS:
                add(phrase)
    return aliases[:40]


def _extract_comment_line(code: str, prefix: str) -> str:
    pat = re.compile(rf"^\s*#\s*{re.escape(prefix)}\s*:\s*(.+)$", re.I | re.M)
    m = pat.search(code or "")
    return squash(m.group(1)) if m else ""


def _safe_literal_assign(tree: ast.Module, names: tuple[str, ...]) -> dict[str, Any]:
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in names:
                    try:
                        val = ast.literal_eval(node.value)
                        if isinstance(val, dict):
                            return {str(k): v for k, v in val.items()}
                    except (ValueError, SyntaxError):
                        pass
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id in names:
            if node.value is not None:
                try:
                    val = ast.literal_eval(node.value)
                    if isinstance(val, dict):
                        return {str(k): v for k, v in val.items()}
                except (ValueError, SyntaxError):
                    pass
    return {}


def solve_accepts_params(code: str, call: str = "solve") -> bool:
    """Return True if ``def solve(...)`` accepts a second parameter or keyword-only ``params``."""
    try:
        tree = ast.parse(code or "")
    except SyntaxError:
        return False
    fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == call), None)
    if fn is None:
        return False
    n_pos = len(fn.args.posonlyargs) + len(fn.args.args)
    return n_pos >= 2 or any(a.arg == "params" for a in fn.args.kwonlyargs)


def _describe_value(val: Any) -> str:
    if val is None:
        return "null"
    if isinstance(val, bool):
        return f"bool (e.g. {json.dumps(val)})"
    if isinstance(val, int):
        return f"int (e.g. {val})"
    if isinstance(val, float):
        return f"float (e.g. {val})"
    if isinstance(val, list):
        sample = json.dumps(val[:3], ensure_ascii=False)[:80]
        return f"list[{len(val)}] (e.g. {sample})"
    if isinstance(val, dict):
        return f"dict({list(val.keys())[:6]})"
    s = str(val)
    return f"str (e.g. {json.dumps(s[:60], ensure_ascii=False)})"


def extract_skill_meta(
    code: str,
    goal: str,
    answer: Any,
    pages: list[Page],
    sites: list[str] | set[str],
) -> dict[str, Any]:
    """Extract reusable skill metadata from a verified ``solve(web[, params])`` program."""
    try:
        tree = ast.parse(code or "")
    except SyntaxError:
        tree = ast.Module(body=[], type_ignores=[])
    has_params = solve_accepts_params(code)
    example_params = _safe_literal_assign(tree, ("PARAMS", "DEFAULT_PARAMS")) if has_params else {}
    raw_hints = _safe_literal_assign(tree, ("PARAM_HINTS", "PARAMS_SCHEMA")) if has_params else {}
    params_schema: dict[str, str] = {}
    for k, v in example_params.items():
        hint = str(raw_hints.get(k) or "").strip()
        type_desc = type(v).__name__ if v is not None else "any"
        params_schema[k] = f"{hint} (type: {type_desc}, example: {json.dumps(v, ensure_ascii=False)[:80]})" if hint else (
            f"type: {type_desc}, example: {json.dumps(v, ensure_ascii=False)[:80]}"
        )
    summary = (
        _extract_comment_line(code, "skill")
        or _extract_comment_line(code, "reading")
        or squash(goal)[:180]
    )
    output_keys = list(answer.keys()) if isinstance(answer, dict) else []
    output_sample = (
        {str(k): _describe_value(v) for k, v in answer.items()} if isinstance(answer, dict) else {"_value": _describe_value(answer)}
    )
    site_list = sorted({s for s in sites if s})
    primary = site_list[0] if site_list else "site"
    sig = hashlib.sha256(
        json.dumps([primary, sorted(output_keys), sorted(params_schema.keys()), summary[:80]], ensure_ascii=False).encode()
    ).hexdigest()[:8]
    skill_id = f"{_slug(primary, 24)}__{_slug(summary, 28)}_{sig}"
    aliases = _extract_aliases(site_list, pages, goal, summary)
    return {
        "version": SKILL_VERSION,
        "skill_id": skill_id,
        "sites": site_list,
        "site_aliases": aliases,
        "summary": summary[:280],
        "has_params": bool(has_params and params_schema),
        "params_schema": params_schema,
        "example_params": example_params,
        "example_goal": squash(goal)[:700],
        "output_keys": output_keys,
        "output_sample": output_sample,
        "example_answer": answer,
        "program": code,
        "urls": list(dict.fromkeys(p.asked for p in pages if p.status < 400)),
        "wait_for": {p.asked: p.wait_for for p in pages if p.wait_for and p.status < 400},
        "needs_browser": sorted({p.asked for p in pages if p.rendered and p.status < 400}),
        "saved_at": time.time(),
    }


def requested_keys(goal: str) -> list[str]:
    """Extract explicitly requested JSON output key names from a question when spelled out."""
    patterns = [
        r"(?:return|output|give)\s+(?:a\s+)?json(?:\s+object)?\s+(?:with\s+)?(?:exactly\s+)?(?:the\s+)?keys?\s*[:\-]?\s*([^\n.?!]+)",
        r"\bjson\s+keys?\s*[:\-]\s*([^\n.?!]+)",
        r"\bexact(?:ly)?\s+(?:the\s+)?keys?\s*[:\-]?\s*([^\n.?!]+)",
    ]
    for pat in patterns:
        m = re.search(pat, goal or "", re.I)
        if not m:
            continue
        chunk = m.group(1)
        # Match identifier-like keys (snake_case or quoted identifiers), stopping at prose clauses
        found: list[str] = []
        for tok in re.findall(r"[`\"']([A-Za-z_][A-Za-z0-9_-]*)[`\"']|\b([a-z][a-z0-9]*(?:_[a-z0-9]+)+)\b", chunk):
            k = tok[0] or tok[1]
            if k and k not in found:
                found.append(k)
        # Also handle simple comma-separated lowercase single-word keys like "keys: answer" or "keys: title, author, and date"
        if not found:
            parts = [p.strip(" `\"'()[]{}") for p in re.split(r",|\band\b", chunk)]
            for p in parts:
                if re.fullmatch(r"[a-z][a-z0-9_]{1,40}", p) and p not in {"the", "with", "only", "for", "from", "that", "shown"}:
                    if p not in found:
                        found.append(p)
        if found:
            return found
    return []


def build_route_prompt(goal: str, candidates: list[dict[str, Any]]) -> str:
    """Build a compact prompt listing only metadata (no raw Python code) for candidate site skills."""
    req = requested_keys(goal)
    catalog = []
    for skill in candidates:
        ex_params = skill.get("example_params") or {}
        schema = skill.get("params_schema") or {}
        # Compact param map: show example value and brief hint once (no redundant duplication)
        compact_params = {}
        for k, v in ex_params.items():
            hint = str(schema.get(k) or "").split(" (type:", 1)[0].strip()
            compact_params[k] = {"example": v, **({"hint": hint[:80]} if hint and not hint.startswith("type:") else {})}
        catalog.append({
            "skill_id": skill["skill_id"],
            "sites": skill.get("sites") or [],
            "summary": (skill.get("summary") or "")[:180],
            "has_params": bool(skill.get("has_params")),
            "example_params": compact_params,
            "example_goal": (skill.get("example_goal") or "")[:240],
            "output_keys": skill.get("output_keys") or [],
            "output_sample": skill.get("output_sample") or {},
        })
    lines = [f"Question:\n{goal}"]
    if req:
        lines.append(f"Asked keys: {json.dumps(req, ensure_ascii=False)}")
    lines.append("Candidate site skills:\n" + json.dumps(catalog, ensure_ascii=False))
    return "\n".join(lines)


def parse_route_decision(
    raw: dict[str, Any] | None,
    candidates: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, dict[str, Any], dict[str, str], dict[str, str], str]:
    """Validate router output strictly. Returns (skill, filled_params, key_map, format_rules, reason)."""
    if not isinstance(raw, dict):
        return None, {}, {}, {}, "invalid router payload"
    decision = str(raw.get("decision") or "").lower()
    confidence = str(raw.get("confidence") or "").lower()
    reason = str(raw.get("reason") or "")[:240]
    if decision != "replay":
        return None, {}, {}, {}, reason or "router chose cold"
    if confidence != "high":
        return None, {}, {}, {}, f"confidence {confidence!r} below high: {reason}"
    missing = [str(x).strip() for x in (raw.get("missing_fields") or []) if str(x).strip()]
    if missing:
        return None, {}, {}, {}, f"missing fields {missing[:4]}: {reason}"
    skill_id = str(raw.get("skill_id") or "")
    by_id = {c["skill_id"]: c for c in candidates}
    skill = by_id.get(skill_id)
    if skill is None:
        return None, {}, {}, {}, f"unknown skill_id {skill_id!r}"

    # Parse delta overrides merged onto example_params (reworded questions need only params=[]!)
    example_params = dict(skill.get("example_params") or {})
    filled: dict[str, Any] = dict(example_params) if skill.get("has_params") else {}
    for item in raw.get("params") or []:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        name = str(item["name"])
        if skill.get("has_params") and example_params and name not in example_params:
            return None, {}, {}, {}, f"unknown param {name!r}"
        raw_val = item.get("value_json")
        if not isinstance(raw_val, str):
            filled[name] = raw_val
            continue
        try:
            filled[name] = json.loads(raw_val)
        except ValueError:
            # Allow unquoted plain string fallback ONLY if the example param was also a string
            ex = example_params.get(name)
            if isinstance(ex, str):
                filled[name] = raw_val
            else:
                return None, {}, {}, {}, f"param {name!r} has non-JSON value {raw_val!r}"

    # Verify every parameter in the skill's schema is present and type-compatible.
    # Explicit null overrides are allowed (e.g. an optional subsection absent on a sibling target);
    # if the skill actually requires the value, its own live assertion will fail and fall back to cold.
    schema_keys = list((skill.get("params_schema") or {}).keys())
    if skill.get("has_params"):
        for k in schema_keys:
            if k not in filled:
                return None, {}, {}, {}, f"required param {k!r} not filled"
            val = filled[k]
            ex = example_params.get(k)
            if val is None:
                continue
            if isinstance(ex, str) and (not isinstance(val, str) or not val.strip()):
                return None, {}, {}, {}, f"param {k!r} expected non-empty str"
            if isinstance(ex, bool) and not isinstance(val, bool):
                return None, {}, {}, {}, f"param {k!r} expected bool"
            if isinstance(ex, int) and not isinstance(ex, bool):
                if isinstance(val, bool) or not isinstance(val, (int, float)):
                    if isinstance(val, str) and re.fullmatch(r"-?\d+", val.strip()):
                        filled[k] = int(val.strip())
                    else:
                        return None, {}, {}, {}, f"param {k!r} expected int"
                elif isinstance(val, float) and val.is_integer():
                    filled[k] = int(val)
    else:
        # 0-param skill: never allow filled params to invent sibling semantics
        if raw.get("params"):
            return None, {}, {}, {}, "zero-param skill cannot take parameter overrides"
        filled = {}

    key_map: dict[str, str] = {}
    for item in raw.get("key_map") or []:
        if isinstance(item, dict) and item.get("from_key") and item.get("to_key"):
            key_map[str(item["from_key"])] = str(item["to_key"])

    format_rules: dict[str, str] = {}
    for item in raw.get("format_rules") or []:
        if isinstance(item, dict) and item.get("key") and item.get("rule"):
            format_rules[str(item["key"])] = str(item["rule"]).strip()

    return skill, filled, key_map, format_rules, reason


# ---- Deterministic output normalisation ------------------------------------------------------------------------

_DATE_PATTERNS = (
    "%Y-%m-%d",
    "%d %B %Y",
    "%d %b %Y",
    "%B %d, %Y",
    "%b %d, %Y",
    "%B %d %Y",
    "%b %d %Y",
    "%Y/%m/%d",
    "%d/%m/%Y",
    "%m/%d/%Y",
    "%B %Y",
    "%b %Y",
)


def _parse_date(text: str) -> tuple[datetime, bool] | None:
    """Parse a date string; returns (datetime, has_day)."""
    cleaned = squash(text).strip("., ")
    for fmt in _DATE_PATTERNS:
        try:
            dt = datetime.strptime(cleaned, fmt)
            return dt, ("%d" in fmt)
        except ValueError:
            continue
    return None


def _format_one(value: Any, rule: str) -> Any:
    if value is None or not rule or rule == "verbatim":
        return value
    low = rule.lower()
    if low == "date_iso" and isinstance(value, str):
        parsed = _parse_date(value)
        if parsed and parsed[1]:
            return parsed[0].strftime("%Y-%m-%d")
        return value
    if low == "date_d_month_yyyy" and isinstance(value, str):
        parsed = _parse_date(value)
        if parsed and parsed[1]:
            return f"{parsed[0].day} {parsed[0].strftime('%B %Y')}"
        return value
    if low == "date_month_d_yyyy" and isinstance(value, str):
        parsed = _parse_date(value)
        if parsed and parsed[1]:
            return f"{parsed[0].strftime('%B')} {parsed[0].day}, {parsed[0].year}"
        return value
    if low == "date_month_yyyy" and isinstance(value, str):
        parsed = _parse_date(value)
        if parsed:
            return parsed[0].strftime("%B %Y")
        return value
    if low == "list_str":
        if isinstance(value, list):
            return [squash(str(x)) for x in value]
        if isinstance(value, str):
            parts = [squash(p) for p in re.split(r"\s*[,;]\s*", value) if squash(p)]
            return parts if parts else value
        return value
    if low == "join_comma":
        if isinstance(value, list):
            return ", ".join(squash(str(x)) for x in value)
        return value
    if low == "bare_name" and isinstance(value, str):
        m = re.fullmatch(r"\s*[A-Za-z_][A-Za-z0-9_]*\(\s*([^()]+?)\s*\)\s*", value)
        return m.group(1).strip() if m else value
    if low == "wrap_library" and isinstance(value, str):
        s = value.strip()
        if s and not s.startswith("library("):
            return f"library({s})"
        return s
    if low.startswith("strip_prefix:") and isinstance(value, str):
        prefix = rule[len("strip_prefix:"):]
        if prefix and value.lower().startswith(prefix.lower()):
            return value[len(prefix):].strip()
        return value
    if low == "int":
        if isinstance(value, bool):
            return value
        if isinstance(value, int):
            return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
        if isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
            return int(value.strip())
        return value
    if low == "float":
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return float(value)
        if isinstance(value, str):
            try:
                return float(value.strip().replace(",", ""))
            except ValueError:
                return value
        return value
    if low == "str":
        return str(value)
    if low == "bool":
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            if value.strip().lower() in ("true", "yes", "1"):
                return True
            if value.strip().lower() in ("false", "no", "0"):
                return False
        return value
    return value


def normalize_output(
    answer: Any,
    key_map: dict[str, str] | None = None,
    format_rules: dict[str, str] | None = None,
) -> Any:
    """Apply optional key remapping and deterministic format normalisation to a replay answer."""
    if not isinstance(answer, dict):
        return answer
    out: dict[str, Any] = {}
    kmap = key_map or {}
    frules = format_rules or {}
    for k, v in answer.items():
        new_k = kmap.get(k, k)
        rule = frules.get(new_k) or frules.get(k) or ""
        out[new_k] = _format_one(v, rule) if rule else v
    return out


# ---- Replay safety checks (zero tolerance for added wrong answers) --------------------------------------------

def _norm(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _norm(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_norm(v) for v in value]
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return round(float(value), 6)
    return squash(str(value))


def params_differ(a: dict[str, Any] | None, b: dict[str, Any] | None) -> bool:
    return _norm(a or {}) != _norm(b or {})


def validate_replay_result(
    skill: dict[str, Any],
    filled_params: dict[str, Any],
    answer: Any,
    pages: list[Page],
    goal: str,
    key_map: dict[str, str] | None = None,
) -> str:
    """Return empty string if replay output passes all safety checks, else a rejection reason."""
    if answer is None or answer == {} or answer == []:
        return "replay returned empty answer"
    live_pages = [p for p in pages if p.status < 400]
    if not live_pages:
        return "replay opened no live (<400) page"
    expected_keys = skill.get("output_keys") or []
    if expected_keys:
        if not isinstance(answer, dict):
            return "replay returned non-dict for dict skill"
        kmap = key_map or {}
        mapped_expected = [kmap.get(k, k) for k in expected_keys]
        missing = [k for k in mapped_expected if k not in answer]
        if missing:
            return f"replay missing expected keys: {missing[:4]}"
    req = requested_keys(goal)
    if req and isinstance(answer, dict):
        missing_req = [k for k in req if k not in answer]
        if missing_req:
            return f"replay missing goal-requested keys: {missing_req[:4]}"

    # Check unexpected None values (allowed only if example_answer had None OR explicit absent/not-found answer)
    example_answer = skill.get("example_answer")
    is_absent = isinstance(answer, dict) and answer.get("found") is False
    if isinstance(answer, dict) and isinstance(example_answer, dict) and not is_absent:
        kmap = key_map or {}
        inv_map = {kmap.get(k, k): k for k in example_answer}
        for k, v in answer.items():
            orig_k = inv_map.get(k, k)
            if v is None and example_answer.get(orig_k) is not None:
                return f"replay produced unexpected null for key {k!r}"

    # Entity-leak guard: if params changed to a sibling target, returning the exact same multi-field
    # (or long-string) answer as the cold example strongly indicates a hardcoded URL/entity bug.
    if params_differ(filled_params, skill.get("example_params")) and isinstance(example_answer, dict) and isinstance(answer, dict):
        kmap = key_map or {}
        remapped_ex = {kmap.get(k, k): v for k, v in example_answer.items()}
        if _norm(answer) == _norm(remapped_ex):
            has_nontrivial = len(answer) >= 2 or any(isinstance(v, str) and len(v) >= 4 for v in answer.values())
            if has_nontrivial:
                return "sibling replay returned identical answer to example_params (possible hardcoded entity)"
    return ""


# ---- Per-site skill store --------------------------------------------------------------------------------------

class SkillStore:
    """Stores both exact-goal pointers (for $0 repeats) and reusable per-site parameterised skills."""

    def __init__(self, root: str | os.PathLike | None = None):
        base = root or os.environ.get("ATLAS_PLAN_CACHE_DIR") or (Path.home() / ".atlas" / "plans")
        self.root = Path(base) / "pilot"
        self.skills_root = self.root / "skills"
        self._lock = threading.Lock()

    @staticmethod
    def key(goal: str, commit_approved: bool, version: int = 1) -> str:
        return hashlib.sha256(json.dumps([version, squash(goal), bool(commit_approved)]).encode()).hexdigest()[:32]

    def _atomic_write(self, path: Path, record: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)

    def load(self, key: str) -> dict[str, Any] | None:
        try:
            return json.loads((self.root / f"{key}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def save(self, key: str, record: dict[str, Any]) -> None:
        self._atomic_write(self.root / f"{key}.json", record)

    def save_skill(self, skill: dict[str, Any]) -> None:
        skill_id = str(skill.get("skill_id") or "")
        if not skill_id:
            return
        sites = skill.get("sites") or ["_general"]
        primary = _slug(sites[0], 40)
        self._atomic_write(self.skills_root / primary / f"{skill_id}.json", skill)

    def load_skill(self, skill_id: str) -> dict[str, Any] | None:
        if not self.skills_root.exists() or not skill_id:
            return None
        for path in self.skills_root.glob(f"*/{skill_id}.json"):
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None
        return None

    def mark_skill_failure(self, skill_id: str) -> None:
        if not self.skills_root.exists() or not skill_id:
            return
        for path in self.skills_root.glob(f"*/{skill_id}.json"):
            try:
                rec = json.loads(path.read_text(encoding="utf-8"))
                rec["failures"] = int(rec.get("failures") or 0) + 1
                self._atomic_write(path, rec)
            except (OSError, ValueError):
                pass
            return

    def all_skills(self) -> list[dict[str, Any]]:
        if not self.skills_root.exists():
            return []
        found: list[dict[str, Any]] = []
        for path in self.skills_root.glob("*/*.json"):
            try:
                rec = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(rec, dict) and rec.get("skill_id") and rec.get("program"):
                    found.append(rec)
            except (OSError, ValueError):
                continue
        return found

    def candidates(self, goal: str, sites: set[str], most: int = 5) -> list[dict[str, Any]]:
        """Rank saved per-site skills relevant to ``goal`` (by URL host OR site/brand alias overlap)."""
        skills = self.all_skills()
        if not skills:
            return []
        goal_low = squash(goal).lower()
        goal_toks = _tokens(goal_low)
        scored: list[tuple[float, float, dict[str, Any]]] = []
        for sk in skills:
            sk_sites = set(sk.get("sites") or [])
            score = 0.0
            if sites and (sites & sk_sites):
                score += 100.0
            # Match domain stems and brand aliases in prose (handles reworded questions with no explicit URL!)
            for alias in sk.get("site_aliases") or []:
                al = str(alias).lower().strip()
                if len(al) < 3:
                    continue
                if " " in al:
                    if al in goal_low:
                        score += 35.0
                else:
                    if re.search(rf"(?<![a-z0-9]){re.escape(al)}(?![a-z0-9])", goal_low):
                        score += 40.0 if al in _domain_stems(sk_sites) else 15.0
            # Content token overlap bonus (capped so generic words alone never trigger an unrelated site)
            sk_toks = _tokens(
                " ".join([
                    sk.get("summary") or "",
                    " ".join(sk.get("output_keys") or []),
                    " ".join(sk.get("site_aliases") or []),
                ])
            )
            overlap = len(goal_toks & sk_toks)
            if score > 0:
                score += min(25.0, overlap * 2.5)
            elif overlap >= 5:
                # Strong content overlap even when neither URL nor brand alias matched verbatim
                score += overlap * 3.0
            if score >= 18.0:
                # Prefer parameterised, zero-failure skills, then newest saved
                fail_pen = -5.0 * min(3, int(sk.get("failures") or 0))
                tie = (1.0 if sk.get("has_params") else 0.0) + float(sk.get("saved_at") or 0) * 1e-12
                scored.append((score + fail_pen, tie, sk))
        scored.sort(key=lambda x: (-x[0], -x[1]))
        return [sk for _, _, sk in scored[:most]]

    def for_sites(self, sites: set[str], skip: str, most: int = 2) -> list[dict[str, Any]]:
        """Programs that worked before on any of these sites, newest first (compatibility + cold hints)."""
        found: list[dict[str, Any]] = []
        seen_progs: set[str] = set()
        for sk in self.all_skills():
            if sites & set(sk.get("sites") or []):
                prog = sk.get("program") or ""
                if prog and prog not in seen_progs:
                    seen_progs.add(prog)
                    found.append({"goal": sk.get("example_goal") or sk.get("summary") or "", "program": prog,
                                  "saved_at": sk.get("saved_at") or 0})
        for path in self.root.glob("*.json") if self.root.exists() else []:
            record = self.load(path.stem)
            if record and path.stem != skip and sites & set(record.get("sites") or []):
                prog = record.get("program") or ""
                if prog and prog not in seen_progs:
                    seen_progs.add(prog)
                    found.append(record)
        return sorted(found, key=lambda r: -float(r.get("saved_at") or 0))[:most]
