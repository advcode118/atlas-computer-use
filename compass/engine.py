"""Compass v1 core engine: v10-freeze execution + PR #198 parameterised skill router
+ single cold solver + lightweight evidence auditor + automatic stock Browser Use fallback
+ learning from every successful run (including fallback runs).
"""
from __future__ import annotations

import ast
import atexit
import contextlib
import hashlib
import io
import json
import os
import re
import secrets
import threading
import time
import tokenize
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import urlsplit

from atlas.compass import progrun
from atlas.compass.pageweb import BrowserChoice, BrowserThread, Page, Web, registrable, squash
from atlas.compass.digest import digest, goal_urls
from atlas.compass.progworker import plain
from atlas.compass.skills import (
    _extract_aliases,
    _extract_comment_line,
    _safe_literal_assign,
    _slug,
    normalize_output,
    solve_accepts_params,
)
from compass import open_models
from compass.browser_use import FallbackOutcome, HandoffContext, run_browser_use_sync, validate_fallback_outcome
from compass.diagnostics import build_diagnostics
from compass.quick import QUICK_SCHEMA, QUICK_SYSTEM, QuickAnswer, quick_answer
from compass.spend import AuthenticationError, BudgetExceeded, SpendLedger, default_ledger, is_nebius, responses_call
from compass.store import CompassStore, goal_key, hash_answer
from compass.sessions import split_login
from compass.verify import (
    PageEvidence,
    _iter_scalars,
    _token_bounded_in,
    check_safe_request,
    compute_param_on_page,
    fold,
    normalize_start_url,
    params_differ,
    skill_uses_params,
    verify_live_answer,
)

_WARM_LOCK = threading.Lock()
_WARMED = False

# ---- Prompts & strict JSON schemas -----------------------------------------------------------------------------

SOLVER_SYSTEM = """You answer a web task by writing a reusable, parameterised Python skill that reads the answer fresh from live web pages.

You receive the task, the start URL, and a digest of opened pages. Reply with exactly ONE ```python block and nothing else.
- If the already-opened page digest already shows the data or exact URL/table structure you need, define `PARAMS`, `PARAM_HINTS`, and `solve(web, params=PARAMS)` directly on Turn 1 without wasting an extra exploration turn.
- Otherwise, write short Python that print()s what you still need to inspect (do NOT define `solve` yet). You get printed output back.
- Once you know the exact navigation and extraction logic, define a reusable parameterised site skill:
  - Line 1: `# skill: <one concise sentence describing this reusable lookup on this site>`
  - Line 2: `# reading: <brief note on exact wording/format interpretation>`
  - Define `PARAMS = {...}` containing ONLY the variable target inputs from the task (e.g., item/package/command/currency/TLD/rank/row/number/id — usually 1 to 3 keys). Keep fixed site URLs, navigation labels, and site structure in code, NOT in `PARAMS`.
  - Define `PARAM_HINTS = {...}` briefly explaining each key's format (e.g., `{"gem": "RubyGem name slug, e.g. 'rails'"}`).
  - Define `def solve(web, params=PARAMS):` that:
    1. Always reads live pages via `web.get(...)` / `web.get_many(...)` / `web.browser(...)` starting from the start URL or constructing the target URL cleanly from `params`. NEVER hardcode the current task's entity/rank/query inside `solve()`.
    2. Matches target labels/names case-insensitively and raises `ValueError("not found")` if the target row/item/element for `params` is missing (NEVER silently return a wrong item or fallback row).
    3. When a page displays a primary/current/default value in its header or summary alongside a full history list that includes prerelease/alpha/beta/dev/rc/preview entries, read the primary/stable default value unless the task explicitly asks for prereleases/betas/alphas. Write every condition the task states (stable, a platform, newest, oldest) into the code even when this item does not need it; the skill will run for items that do.
    4. Returns a dict `{"answer": <exact requested value>}` (or a dict with the exact JSON keys if the task explicitly asks for JSON keys). Follow any format instruction in the task verbatim (e.g., "Return only the version number", "YYYY-MM-DD", "owner/repo").
- If the task asks to purchase, pay, book, post, delete, or submit something with side effects, reply only: `APPROVAL_REQUIRED: <why>`
- If the live pages genuinely cannot answer the task, reply only: `CANNOT_ANSWER: <why>`

Available in code (no network imports, no file I/O; standard library re/json/math/datetime/urllib.parse/html/collections available):
- `web.get(url, render=False, wait_for="") -> Page` (`render=True` uses real headless Chromium for JS-rendered pages; `wait_for="text or CSS"` waits for late content)
- `web.get_many([urls], render=False, wait_for="") -> [Page]` (parallel fetch)
- `Page`: `.url`, `.status`, `.title`, `.text` (visible text lines, table cells joined by ` | `), `.lines`, `.html`, `.links` (`[(text, abs_url)]`), `.tables` (`[Table]` with `.caption`, `.header`, `.rows`, `.grid`, `.dicts()`), `.soup` (BeautifulSoup/lxml), `.select(css)`, `.json()`, `.ld_json()`, `.csv()`, `.find(regex)`
- `web.browser(url)` -> interactive session (`s.fill`, `s.click`, `s.choose`, `s.press("Enter")`, `s.scroll`, `s.wait_for`, `s.go`, `s.page()`)
"""

ROUTE_SYSTEM = """Strict skill router. Decide if ONE saved site skill completely answers the new task.

Rules:
- decision="replay" ONLY if confidence="high": same site, same navigation/extraction workflow, and the skill extracts the exact requested field/answer (otherwise decision="cold"). Never guess.
- params: list ONLY parameters whose value CHANGES from example_params (empty [] if all values stay the same, e.g. a reworded version of the same target). Encode each value as JSON in value_json.
- key_map: list ONLY keys to rename from output_keys to match newly asked JSON keys (empty [] if unchanged).
- format_rules: list ONLY keys needing deterministic formatting (allowed: verbatim|date_iso|date_d_month_yyyy|date_month_d_yyyy|date_month_yyyy|list_str|join_comma|bare_name|int|float|str|bool|strip_prefix:<prefix>).
- select_keys: list subset of output_keys if the task asks for only some of the skill's keys (empty [] to keep all).
- unwrap_key: set to a single key name ONLY if the skill returns a multi-key dict and the task asks for a single plain answer matching that key (else "").
- A skill with has_params=false may ONLY replay an exact/reworded same target, NEVER a different sibling target.
- open_urls: only when decision="cold", up to 3 full addresses most likely to SHOW the answer to the new task, best first, following the site's real address pattern ([] when replaying).
- Keep reason under 10 words."""

ROUTE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "decision",
        "skill_id",
        "confidence",
        "params",
        "key_map",
        "format_rules",
        "select_keys",
        "unwrap_key",
        "open_urls",
        "reason",
    ],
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
        "select_keys": {"type": "array", "items": {"type": "string"}},
        "unwrap_key": {"type": "string"},
        "open_urls": {"type": "array", "items": {"type": "string"}},
        "reason": {"type": "string"},
    },
}

AUDIT_SYSTEM = """Strict answer verifier. You are shown a web task, the extraction code that ran on live pages, the returned answer, and live page evidence snippets.

Decide if the returned answer accurately, completely, and unambiguously answers the task based on the live page evidence:
- verdict="pass" ONLY if the answer directly matches what the task asked for (right entity/row/rank/column/field, right format, grounded in the live evidence, no truncation or wrong item, and not a prerelease/alpha/beta/dev version when the task asked for the latest/current version without requesting prereleases).
- verdict="unsure" if anything looks mismatched, ambiguous, wrong column/row/rank, wrong format, prerelease instead of stable default, or unsupported by the evidence.
Keep reason concise (under 20 words)."""

AUDIT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["verdict", "reason"],
    "properties": {
        "verdict": {"type": "string", "enum": ["pass", "unsure"]},
        "reason": {"type": "string"},
    },
}

LEARN_SYSTEM = SOLVER_SYSTEM.replace(
    "You answer a web task by writing a reusable, parameterised Python skill that reads the answer fresh from live web pages.",
    "A web task has just been answered. You write the reusable, parameterised Python skill that will read the same kind of answer fresh from the live pages next time, for other items too.",
).replace(
    "You receive the task, the start URL, and a digest of opened pages.",
    "You receive the task, the answer found, and a digest of the opened pages. Running your skill with its default PARAMS must give that answer.",
) + """
The skill will be run for items you have not seen:
- Put every condition the task states into the code (stable, not a prerelease or development build, a given platform, newest, oldest), even when this item happens not to need it.
- Go straight to the page that shows the answer when its address can be built from `params`. Fewer pages is faster.
- Find the value by its label or position in the page's structure, never by what this item's value looks like. Do not assume its length, wording or number of parts.
- Raise ValueError rather than return something doubtful."""


_LEARNERS: set[threading.Thread] = set()


def _join_learners() -> None:
    for t in list(_LEARNERS):
        t.join()


# A script that ends right after its answer still saves what it learned. This has to run before Python shuts its thread
# pools, which a plain atexit hook does not.
getattr(threading, "_register_atexit", atexit.register)(_join_learners)


@dataclass
class CompassResult:
    status: str  # "verified" | "fallback" | "unsure" | "approval_required" | "signed_out" | "error"
    answer: Any
    source: str  # "exact_replay" | "reworded_replay" | "sibling_replay" | "cold_skill" | "browser_use_fallback" | "unsure" | "approval_required"
    reused: bool = False
    learned: bool = False
    skill_id: str | None = None
    reason: str | None = None
    evidence: list[PageEvidence] = field(default_factory=list)
    elapsed_s: float = 0.0
    model_calls: int = 0
    usd: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status in ("verified", "fallback") and self.answer is not None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "status": self.status,
            "answer": self.answer,
            "source": self.source,
            "reused": self.reused,
            "learned": self.learned,
            "skill_id": self.skill_id,
            "reason": self.reason,
            "evidence": [e.to_dict() for e in self.evidence],
            "elapsed_s": round(self.elapsed_s, 3),
            "model_calls": self.model_calls,
            "usd": round(self.usd, 6),
            "metadata": self.metadata,
        }


@dataclass
class _Meter:
    calls: int = 0
    usd: float = 0.0
    model_s: float = 0.0
    lock: threading.Lock = field(default_factory=threading.Lock)

    def add(self, *, calls: int = 0, usd: float = 0.0, model_s: float = 0.0) -> None:
        with self.lock:
            self.calls += int(calls)
            self.usd += float(usd)
            self.model_s += float(model_s)


def _ensure_warmed() -> None:
    global _WARMED
    if _WARMED:
        return
    with _WARM_LOCK:
        if _WARMED:
            return
        _WARMED = True
    progrun.warm_up()


def _quiet(fn: Callable, *args: Any) -> None:
    try:
        fn(*args)
    except Exception:  # noqa: BLE001
        pass


def _unique_pages(pages: list[Page]) -> list[Page]:
    return list({id(p): p for p in pages}.values())


_EXPLICIT_JSON_RE = re.compile(
    r"\b(?:return|output|reply\s+with|give)\s+(?:a\s+|valid\s+)?json\b"
    r"|\bjson\s+(?:object|dict|with\s+keys?)\b"
    r"|\bwith\s+keys?\s*[:\-]",
    re.I,
)


def _unwrap_single_answer(value: Any, *, task: str) -> Any:
    """If the task didn't explicitly ask for a JSON dict and solve returned {'answer': X}, unwrap X for ergonomics."""
    if isinstance(value, dict) and list(value.keys()) == ["answer"]:
        if not _EXPLICIT_JSON_RE.search(task or ""):
            return value["answer"]
    return value


def _derive_task_template(task: str, params: dict[str, Any]) -> str:
    """Derive a generic, site-agnostic regex template from `(task, params)` with zero stored answers.

    Replaces exact bounded occurrences of every parameter value in `task` with named capture groups
    (and backreferences if a parameter appears more than once). Returns "" if any parameter cannot
    be cleanly localized in `task`.
    """
    text = squash(task)
    if not text or not params or len(params) > 4:
        return ""
    spans: list[tuple[int, int, str, Any]] = []
    # Match longer parameter values first so shorter values don't steal substrings
    ordered = sorted(params.items(), key=lambda kv: -len(str(kv[1])))
    used_mask = [False] * len(text)
    matched_keys: set[str] = set()

    for key, val in ordered:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(key)):
            return ""
        if isinstance(val, bool) or val is None:
            return ""
        raw = str(val).strip()
        if not raw:
            return ""
        if isinstance(val, (int, float)):
            pat = rf"(?<![A-Za-z0-9_.]){re.escape(raw)}(?![A-Za-z0-9_.])"
        else:
            pat = rf"(?<![A-Za-z0-9_]){re.escape(raw)}(?![A-Za-z0-9_])"
        found_any = False
        for m in re.finditer(pat, text, re.I):
            s, e = m.span()
            if any(used_mask[s:e]):
                continue
            for idx in range(s, e):
                used_mask[idx] = True
            spans.append((s, e, str(key), val))
            found_any = True
        if found_any:
            matched_keys.add(str(key))

    if len(matched_keys) != len(params):
        return ""

    spans.sort(key=lambda item: item[0])
    out_parts: list[str] = ["^"]
    seen_groups: set[str] = set()
    cursor = 0
    for s, e, key, val in spans:
        out_parts.append(re.escape(text[cursor:s]))
        if key in seen_groups:
            out_parts.append(f"(?P={key})")
        else:
            seen_groups.add(key)
            if isinstance(val, int):
                grp = r"-?\d+"
            elif isinstance(val, float):
                grp = r"-?\d+(?:\.\d+)?"
            else:
                after = text[e : e + 1]
                if after in ("'", '"', "`", ")", "]", "}"):
                    grp = rf"[^{re.escape(after)}\n]{{1,80}}"
                elif " " in str(val).strip():
                    grp = r"[^\n\"'`,;?!()]{1,80}"
                else:
                    grp = r"[^\s,;?!\"'`()]{1,80}"
            out_parts.append(f"(?P<{key}>{grp})")
        cursor = e
    out_parts.append(re.escape(text[cursor:]))
    out_parts.append("$")
    tpl = "".join(out_parts)
    try:
        re.compile(tpl, re.I)
    except re.error:
        return ""
    return tpl


_QUALIFIER_RE = re.compile(
    r"\b(?:in|on|at|from|during|before|after|since|for|between|when|where|with|without|as of|versus|vs)\b"
    r"|\b(?:19|20)\d{2}\b",
    re.I,
)


def _match_skill_template(task: str, skill: dict[str, Any], *, start_url: str = "") -> dict[str, Any] | None:
    """Try matching `task` against a skill's learned parameterised templates (zero model calls)."""
    if not skill.get("has_params"):
        return None
    # C2: Never apply a template learned on a different start URL (e.g. /us/ vs /uk/, v1 vs v2 docs)
    sk_start = normalize_start_url(skill.get("start_url") or "")
    cur_start = normalize_start_url(start_url)
    if sk_start and cur_start and sk_start != cur_start:
        return None
    templates = skill.get("templates") or []
    example_params = skill.get("example_params") or {}
    if not templates or not example_params:
        return None
    text = squash(task)
    for tpl in templates:
        try:
            m = re.fullmatch(tpl, text, re.I)
        except re.error:
            continue
        if not m:
            continue
        gd = m.groupdict()
        filled = dict(example_params)
        valid = True
        for k, ex in example_params.items():
            if k not in gd:
                valid = False
                break
            raw_v = (gd[k] or "").strip()
            if not raw_v:
                valid = False
                break
            if isinstance(ex, int) and not isinstance(ex, bool):
                if not re.fullmatch(r"-?\d+", raw_v):
                    valid = False
                    break
                filled[k] = int(raw_v)
            elif isinstance(ex, float):
                try:
                    filled[k] = float(raw_v)
                except ValueError:
                    valid = False
                    break
            elif isinstance(ex, str):
                # H2: Reject multi-word captures that swallow extra temporal/prepositional qualifiers
                ex_words = ex.split()
                cap_words = raw_v.split()
                if len(cap_words) > max(3, len(ex_words) + 2):
                    valid = False
                    break
                if len(cap_words) > len(ex_words) and _QUALIFIER_RE.search(raw_v) and not _QUALIFIER_RE.search(ex):
                    valid = False
                    break
                filled[k] = raw_v
            else:
                valid = False
                break
        if valid:
            return filled
    return None


def _answer_tokens_to_scrub(raw_answer: Any, task: str) -> list[str]:
    """Return non-trivial string and numeric answer values (including comma/non-comma variants) not in `task`."""
    task_low = fold(task)
    task_nocomma = re.sub(r"(?<=\d),(?=\d{3}\b)", "", task_low)
    ans_strs, ans_nums = _iter_scalars(raw_answer)
    tokens: list[str] = []

    def _add_num_variants(num_val: int | float) -> None:
        if abs(num_val) <= 12 and not isinstance(num_val, float):
            return
        if isinstance(num_val, float) and num_val.is_integer():
            num_val = int(num_val)
        plain_s = str(num_val)
        if plain_s.casefold() in task_nocomma:
            return
        tokens.append(plain_s)
        if isinstance(num_val, int) and abs(num_val) >= 1000:
            tokens.append(f"{num_val:,}")
        elif isinstance(num_val, float) and abs(num_val) >= 1000:
            tokens.append(f"{num_val:,}")

    for s in ans_strs:
        fs = fold(s)
        if len(fs) < 3 or fs in task_low:
            continue
        tokens.append(s)
        sq = squash(s)
        if sq and sq != s:
            tokens.append(sq)
        # Comma <-> non-comma variants for numeric strings like "48,213" or "48213" or "$1,250.00"
        nocomma = re.sub(r"(?<=\d),(?=\d{3}\b)", "", s)
        if nocomma != s and fold(nocomma) not in task_nocomma:
            tokens.append(nocomma)
        for m in re.finditer(r"(?<![A-Za-z0-9])\d{1,3}(?:,\d{3})+(?:\.\d+)?(?![A-Za-z0-9])", s):
            raw_num = m.group(0)
            stripped = raw_num.replace(",", "")
            if stripped.casefold() not in task_nocomma:
                tokens.append(raw_num)
                tokens.append(stripped)
        for m in re.finditer(r"(?<![A-Za-z0-9,])\d{4,}(?:\.\d+)?(?![A-Za-z0-9,])", s):
            raw_num = m.group(0)
            if raw_num.casefold() not in task_nocomma:
                try:
                    val: int | float = float(raw_num) if "." in raw_num else int(raw_num)
                    _add_num_variants(val)
                except ValueError:
                    pass
    for n in ans_nums:
        _add_num_variants(n)
    return sorted(set(tokens), key=len, reverse=True)


def _scrub_answers_from_text(text: str, raw_answer: Any, task: str) -> str:
    """Remove any extracted string or numeric answer literals (not in `task`) from comments/hints/docstrings."""
    if not text:
        return ""
    out = text
    for tok in _answer_tokens_to_scrub(raw_answer, task):
        parts = re.split(r"\s+", tok.strip())
        if len(parts) > 1:
            pat = r"\s+".join(re.escape(p) for p in parts if p)
        else:
            pat = re.escape(tok)
        out = re.sub(pat, "[redacted]", out, flags=re.I)
    return out


def _scrub_code_comments(code: str, raw_answer: Any, task: str) -> str:
    """Scrub extracted answer values from ALL comments, docstrings, bare strings, and PARAM_HINTS."""
    tokens = _answer_tokens_to_scrub(raw_answer, task)
    if not tokens or not code:
        return code

    # Collect (start_line, start_col, end_line, end_col, is_byte_col) spans.
    # ast col_offset/end_col_offset are UTF-8 byte offsets; tokenize columns are character offsets.
    target_spans: list[tuple[int, int, int, int, bool]] = []
    try:
        tree = ast.parse(code)
        # Module, class, function docstrings AND any standalone bare string expression statements
        for node in ast.walk(tree):
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                val = node.value
                if val.end_lineno is not None:
                    target_spans.append((val.lineno, val.col_offset, val.end_lineno, val.end_col_offset or 0, True))
        # Multi-line or single-line PARAM_HINTS / PARAMS_SCHEMA assignments
        for node in tree.body:
            is_hints = (
                isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id in ("PARAM_HINTS", "PARAMS_SCHEMA") for t in node.targets)
            ) or (
                isinstance(node, ast.AnnAssign)
                and isinstance(node.target, ast.Name)
                and node.target.id in ("PARAM_HINTS", "PARAMS_SCHEMA")
            )
            if is_hints and node.value is not None:
                for sub in ast.walk(node.value):
                    if isinstance(sub, ast.Constant) and isinstance(sub.value, str) and sub.end_lineno is not None:
                        target_spans.append((sub.lineno, sub.col_offset, sub.end_lineno, sub.end_col_offset or 0, True))
    except SyntaxError:
        pass

    # Add ALL comment tokens (full-line AND inline trailing comments) via tokenize
    try:
        for tok in tokenize.generate_tokens(io.StringIO(code).readline):
            if tok.type == tokenize.COMMENT:
                target_spans.append((tok.start[0], tok.start[1], tok.end[0], tok.end[1], False))
    except tokenize.TokenError:
        pass

    if not target_spans:
        return code

    # Split ONLY on Python parser line endings (\r\n, \r, \n) so \f or U+2028 never shift line numbers!
    lines = [m.group(0) for m in re.finditer(r"[^\r\n]*(?:\r\n|\r|\n|$)", code)]
    if lines and lines[-1] == "":
        lines.pop()
    line_starts = [0]
    for ln in lines:
        line_starts.append(line_starts[-1] + len(ln))

    def to_offset(ln: int, col: int, is_byte: bool) -> int:
        idx = max(0, min(ln - 1, len(lines) - 1)) if lines else 0
        line_text = lines[idx] if idx < len(lines) else ""
        if is_byte:
            char_col = len(line_text.encode("utf-8")[:col].decode("utf-8", errors="ignore"))
        else:
            char_col = col
        return min(len(code), line_starts[idx] + char_col)

    raw_char_spans = sorted(
        {(to_offset(s_l, s_c, is_b), to_offset(e_l, e_c, is_b)) for s_l, s_c, e_l, e_c, is_b in target_spans}
    )
    # Merge any overlapping spans before replacing in reverse order
    merged: list[tuple[int, int]] = []
    for s_i, e_i in raw_char_spans:
        if s_i >= e_i:
            continue
        if merged and s_i <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e_i))
        else:
            merged.append((s_i, e_i))

    result = code
    for start_i, end_i in reversed(merged):
        chunk = result[start_i:end_i]
        cleaned = _scrub_answers_from_text(chunk, raw_answer, task)
        if cleaned != chunk:
            result = result[:start_i] + cleaned + result[end_i:]
    return result


def _shallow_urls(start_url: str, pages: list[Page]) -> list[str]:
    """Keep ONLY start_url and shallow (depth <= 1) site entry URLs — never leaf URLs."""
    out: list[str] = []
    if start_url:
        out.append(start_url)
    for p in pages:
        if p.status < 400 and p.asked not in out:
            depth = len([seg for seg in urlsplit(p.asked).path.split("/") if seg])
            if depth <= 1 and len(out) < 3:
                out.append(p.asked)
    return out


def _extract_skill_record(
    code: str,
    task: str,
    start_url: str,
    raw_answer: Any,
    pages: list[Page],
    sites: list[str],
) -> dict[str, Any]:
    """Extract reusable skill metadata WITHOUT storing the extracted answer."""
    clean_code = _scrub_code_comments(code, raw_answer, task)
    try:
        tree = ast.parse(clean_code or "")
    except SyntaxError:
        tree = ast.Module(body=[], type_ignores=[])
    has_params = solve_accepts_params(clean_code)
    example_params = _safe_literal_assign(tree, ("PARAMS", "DEFAULT_PARAMS")) if has_params else {}
    if not example_params:
        has_params = False
    raw_hints = _safe_literal_assign(tree, ("PARAM_HINTS", "PARAMS_SCHEMA")) if has_params else {}
    params_schema: dict[str, str] = {}
    for k, v in example_params.items():
        hint = _scrub_answers_from_text(str(raw_hints.get(k) or "").strip(), raw_answer, task)
        type_desc = type(v).__name__ if v is not None else "any"
        ex_str = json.dumps(v, ensure_ascii=False)[:60]
        params_schema[k] = f"{hint} (type: {type_desc}, example: {ex_str})" if hint else f"type: {type_desc}, example: {ex_str}"

    summary = _scrub_answers_from_text(
        _extract_comment_line(clean_code, "skill") or _extract_comment_line(clean_code, "reading") or squash(task)[:160],
        raw_answer,
        task,
    )
    reading = _scrub_answers_from_text(_extract_comment_line(clean_code, "reading"), raw_answer, task)

    if isinstance(raw_answer, dict):
        output_keys = [str(k) for k in raw_answer.keys()]
        output_types = {str(k): type(v).__name__ for k, v in raw_answer.items()}
    else:
        output_keys = []
        output_types = {"_value": type(raw_answer).__name__}

    site_list = sorted({s for s in sites if s})
    primary = site_list[0] if site_list else "site"
    # C1: Include program content hash in skill_id so distinct skills NEVER collide or overwrite each other!
    prog_hash = hashlib.sha256(clean_code.encode("utf-8")).hexdigest()[:10]
    sig = hashlib.sha256(
        json.dumps([primary, sorted(output_keys), sorted(params_schema.keys()), summary[:80], prog_hash], ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:10]
    skill_id = f"{_slug(primary, 24)}__{_slug(summary, 24)}_{sig}"
    # H7: Never extract aliases from live page titles (titles often contain live answers like versions/headlines!)
    aliases = _extract_aliases(site_list, [], task, "")

    entry_urls = _shallow_urls(start_url, pages)
    answer_salt = secrets.token_hex(16)
    tpl = _derive_task_template(task, example_params) if has_params else ""
    return {
        "skill_id": skill_id,
        "primary_site": primary,
        "sites": site_list,
        "site_aliases": aliases,
        "summary": summary,
        "reading": reading,
        "program": clean_code,
        "has_params": bool(has_params),
        "example_params": example_params,
        "params_schema": params_schema,
        "output_keys": output_keys,
        "output_types": output_types,
        "example_answer_hash": hash_answer(raw_answer, salt=answer_salt),
        "answer_salt": answer_salt,
        "start_url": normalize_start_url(start_url),
        "param_on_page": compute_param_on_page(example_params, pages),
        "urls": entry_urls,
        "wait_for": {p.asked: p.wait_for for p in pages if p.wait_for and p.asked in entry_urls},
        "needs_browser": sorted({p.asked for p in pages if p.rendered and p.asked in entry_urls}),
        "templates": [tpl] if tpl else [],
        "saved_at": time.time(),
    }


_INT_WORDS: dict[int, tuple[str, ...]] = {
    1: ("first", "1st"),
    2: ("second", "2nd", "two"),
    3: ("third", "3rd", "three"),
    4: ("fourth", "4th", "four"),
    5: ("fifth", "5th", "five"),
    6: ("sixth", "6th", "six"),
    7: ("seventh", "7th", "seven"),
    8: ("eighth", "8th", "eight"),
    9: ("ninth", "9th", "nine"),
    10: ("tenth", "10th", "ten"),
    11: ("eleventh", "11th", "eleven"),
    12: ("twelfth", "12th", "twelve"),
    13: ("thirteenth", "13th", "thirteen"),
    14: ("fourteenth", "14th", "fourteen"),
    15: ("fifteenth", "15th", "fifteen"),
    16: ("sixteenth", "16th", "sixteen"),
    17: ("seventeenth", "17th", "seventeen"),
    18: ("eighteenth", "18th", "eighteen"),
    19: ("nineteenth", "19th", "nineteen"),
    20: ("twentieth", "20th", "twenty"),
}
_WORD_TO_INT: dict[str, int] = {w: n for n, ws in _INT_WORDS.items() for w in ws}
_COMPETING_POSITION_WORDS = ("last", "final", "bottom", "previous", "next")


def _extract_task_ints(task_low: str) -> set[int]:
    """Extract all explicit integers and ordinals mentioned in a task string."""
    found: set[int] = set()
    for m in re.finditer(r"(?<![a-z0-9])#?(\d+)(?:st|nd|rd|th)?(?![a-z0-9])", task_low):
        try:
            found.add(int(m.group(1)))
        except ValueError:
            pass
    for word, n in _WORD_TO_INT.items():
        if _token_bounded_in(word, task_low):
            found.add(n)
    return found


def _param_mentioned_in_task(
    val: Any,
    task_ctx: str,
    *,
    task_only: str = "",
    is_defaulted: bool = False,
    all_filled_ints: set[int] | None = None,
) -> bool:
    """Verify a filled router param actually appears in the new task or start_url (H1)."""
    if val is None or isinstance(val, bool):
        return True
    if isinstance(val, int):
        t_low = fold(task_only) if task_only else task_ctx
        task_ints = _extract_task_ints(t_low)
        other_ints = task_ints - (all_filled_ints if all_filled_ints is not None else {val})
        # If the router left an int at its default value, reject when the task mentions any other number/ordinal!
        if is_defaulted and other_ints:
            return False
        if val in task_ints or _token_bounded_in(str(val), task_ctx) or f"#{val}" in task_ctx:
            return True
        if val == 1 and not other_ints and not task_ints:
            if any(_token_bounded_in(w, t_low) for w in _COMPETING_POSITION_WORDS):
                return False
            if _token_bounded_in("top", t_low) or _token_bounded_in("one", t_low):
                return True
        return False
    if isinstance(val, float):
        s = str(int(val)) if val.is_integer() else str(val)
        return _token_bounded_in(s, task_ctx)
    if isinstance(val, str):
        fv = fold(val)
        if len(fv) < 2:
            return True
        variants = (fv, fv.replace("-", " "), fv.replace("_", " "), fv.lstrip("."))
        return any(_token_bounded_in(var, task_ctx) for var in variants if var)
    return True


def _build_route_prompt(task: str, start_url: str, candidates: list[dict[str, Any]]) -> str:
    items = []
    for sk in candidates:
        items.append({
            "skill_id": sk["skill_id"],
            "sites": sk.get("sites") or [],
            "start_url": sk.get("start_url") or "",
            "summary": sk.get("summary") or "",
            "reading": sk.get("reading") or "",
            "has_params": bool(sk.get("has_params")),
            "params_schema": sk.get("params_schema") or {},
            "example_params": sk.get("example_params") or {},
            "output_keys": sk.get("output_keys") or [],
            "output_types": sk.get("output_types") or {},
        })
    return (
        f"New task:\n{task}\n\n"
        f"Start URL: {start_url or '(none)'}\n\n"
        f"Saved skills for this site:\n{json.dumps(items, ensure_ascii=False)}"
    )


def _parse_route_decision(
    raw: dict[str, Any] | None,
    candidates: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, dict[str, Any], dict[str, str], dict[str, str], list[str], str, str]:
    if not isinstance(raw, dict):
        return None, {}, {}, {}, [], "", "router returned non-dict"
    decision = str(raw.get("decision") or "").lower()
    confidence = str(raw.get("confidence") or "").lower()
    reason = str(raw.get("reason") or "")[:200]
    if decision != "replay" or confidence != "high":
        return None, {}, {}, {}, [], "", reason or f"decision={decision} confidence={confidence}"

    by_id = {sk["skill_id"]: sk for sk in candidates}
    skill = by_id.get(str(raw.get("skill_id") or ""))
    if skill is None:
        return None, {}, {}, {}, [], "", "unknown skill_id"

    example_params = dict(skill.get("example_params") or {})
    has_params = bool(skill.get("has_params"))
    overrides: dict[str, Any] = {}
    for item in raw.get("params") or []:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        name = str(item["name"])
        try:
            overrides[name] = json.loads(str(item.get("value_json") or "null"))
        except ValueError:
            return None, {}, {}, {}, [], "", f"invalid value_json for {name}"

    if not has_params:
        if overrides:
            return None, {}, {}, {}, [], "", "zero-param skill cannot take overrides"
        filled: dict[str, Any] = {}
    else:
        filled = dict(example_params)
        for k, v in overrides.items():
            if k not in example_params and k not in (skill.get("params_schema") or {}):
                return None, {}, {}, {}, [], "", f"unknown param {k!r}"
            filled[k] = v
        # Type-check filled params against example_params
        for k, ex in example_params.items():
            val = filled.get(k)
            if val is None:
                continue
            if isinstance(ex, str) and (not isinstance(val, str) or not val.strip()):
                return None, {}, {}, {}, [], "", f"param {k!r} expected non-empty str"
            if isinstance(ex, bool) and not isinstance(val, bool):
                return None, {}, {}, {}, [], "", f"param {k!r} expected bool"
            if isinstance(ex, int) and not isinstance(ex, bool):
                if isinstance(val, bool):
                    return None, {}, {}, {}, [], "", f"param {k!r} expected int"
                if isinstance(val, str) and re.fullmatch(r"-?\d+", val.strip()):
                    filled[k] = int(val.strip())
                elif isinstance(val, float) and val.is_integer():
                    filled[k] = int(val)
                elif not isinstance(val, int):
                    return None, {}, {}, {}, [], "", f"param {k!r} expected int"

    key_map = {
        str(x["from_key"]): str(x["to_key"])
        for x in (raw.get("key_map") or [])
        if isinstance(x, dict) and x.get("from_key") and x.get("to_key")
    }
    format_rules = {
        str(x["key"]): str(x["rule"]).strip()
        for x in (raw.get("format_rules") or [])
        if isinstance(x, dict) and x.get("key") and x.get("rule")
    }
    select_keys = [str(k) for k in (raw.get("select_keys") or []) if isinstance(k, str) and k]
    unwrap_key = str(raw.get("unwrap_key") or "").strip()
    return skill, filled, key_map, format_rules, select_keys, unwrap_key, reason


def _apply_output_projection(
    value: Any,
    *,
    key_map: dict[str, str] | None = None,
    format_rules: dict[str, str] | None = None,
    select_keys: list[str] | None = None,
    unwrap_key: str = "",
) -> Any:
    out = normalize_output(value, key_map, format_rules)
    if isinstance(out, dict):
        if select_keys:
            out = {k: out[k] for k in select_keys if k in out}
        if unwrap_key:
            # M2: Bad unwrap_key must fail verification cleanly rather than returning unprojected dict
            return out[unwrap_key] if unwrap_key in out else None
    return out


def _answers_roughly_match(a: Any, b: Any) -> bool:
    """Strict agreement check between synthesized skill output (`a`) and Browser Use answer (`b`)."""
    fa = fold(a["answer"] if isinstance(a, dict) and "answer" in a else str(a)).strip(" .\"'`")
    fb = fold(b["answer"] if isinstance(b, dict) and "answer" in b else str(b)).strip(" .\"'`")
    if not fa or not fb:
        return False
    if fa == fb:
        return True
    # H3: Never allow a truncated prefix (like '8.0' vs '8.0.1') — require strict token boundaries
    # AND only when Browser Use wrapped the exact answer in longer prose (fb has spaces/prose).
    if " " in fb and len(fa) >= 2 and len(fb) <= max(200, len(fa) * 4) and _token_bounded_in(fa, fb):
        return True
    return False


class Compass:
    """Unified Compass v1 engine."""

    def __init__(
        self,
        *,
        db_path: str | os.PathLike | None = None,
        store: CompassStore | None = None,
        model: str = "gpt-6.2-sol",
        effort: str = "medium",
        route_effort: str = "low",
        audit_effort: str = "low",
        quick_effort: str = "low",
        learn_effort: str = "low",
        max_turns: int = 6,
        api_key: str | None = None,
        ledger: SpendLedger | None = None,
        complete: Callable[..., dict[str, Any]] | None = None,
        headless: bool = True,
        browser: str | BrowserChoice = "",
    ):
        self.store = store or CompassStore(db_path)
        self.model = model
        self.effort = effort
        self.route_effort = route_effort
        self.audit_effort = audit_effort
        self.quick_effort = quick_effort
        self.learn_effort = learn_effort
        self.max_turns = max_turns
        self.api_key = api_key
        self.ledger = ledger if ledger is not None else default_ledger()
        self._complete = complete or self._default_complete
        self.browser = browser if isinstance(browser, BrowserChoice) else BrowserChoice(browser, headless=headless)
        self.headless = self.browser.headless
        self._learners: list[threading.Thread] = []

    def _default_complete(self, **kwargs: Any) -> dict[str, Any]:
        return responses_call(api_key=self.api_key, ledger=self.ledger, **kwargs)

    def _call_llm(
        self,
        meter: _Meter,
        *,
        system: str,
        messages: list[dict[str, Any]],
        max_out: int,
        effort: str,
        tag: str,
        deadline: float,
        json_schema: dict[str, Any] | None = None,
        schema_name: str = "response",
        cache_system_only: bool = False,
        most_s: float = 90.0,
    ) -> dict[str, Any]:
        left = deadline - time.monotonic()
        if left < 6.0:
            raise TimeoutError("out of time")
        begun = time.monotonic()
        is_open = is_nebius(self.model) and json_schema is not None
        if is_open:
            system, json_schema, effort, most_s = open_models.asked(schema_name, system, json_schema, effort, most_s)
        reply = self._complete(
            model=self.model,
            system=system,
            messages=messages,
            max_out=max_out,
            effort=effort,
            json_schema=json_schema,
            schema_name=schema_name,
            tag=tag,
            timeout=min(most_s, left),
            **({"cache_system_only": True} if cache_system_only else {}),
        )
        meter.add(
            calls=int(reply.get("attempts") or 1),
            usd=float(reply.get("usd") or 0.0),
            model_s=time.monotonic() - begun,
        )
        return open_models.understood(schema_name, reply) if is_open else reply

    # ---- Public single-call API --------------------------------------------------------------------------------

    def run(
        self,
        task: str,
        start_url: str = "",
        *,
        fallback: bool = True,
        learn: bool = True,
        commit_approved: bool = False,
        max_time_s: float = 150.0,
        fallback_runner: Callable[..., FallbackOutcome] | None = None,
    ) -> CompassResult:
        """Run a task on `start_url`: replay learned skill -> cold single solver -> automatic Browser Use fallback."""
        _ensure_warmed()
        started = time.monotonic()
        deadline = started + max_time_s
        meter = _Meter()
        notes: dict[str, Any] = {"model": self.model}

        task_clean = squash(task)
        url_clean = (start_url or "").strip()
        if split_login(url_clean, task_clean)[2]:  # lookups fetch and save addresses as they are
            res = CompassResult(status="error", answer=None, source="unsure", elapsed_s=time.monotonic() - started, metadata=notes,
                                reason="a lookup cannot sign in: use act() for an address with a user name and password")
            notes["diagnostics"] = build_diagnostics(
                status=res.status, source=res.source, reason=res.reason or "",
                elapsed_s=res.elapsed_s, metadata=notes, ok=res.ok,
            )
            return res
        if not url_clean:
            found_urls = goal_urls(task_clean)
            url_clean = found_urls[0] if found_urls else ""

        effective_goal = task_clean if (not url_clean or url_clean in task_clean) else f"{task_clean} (start URL: {url_clean})"
        site_host = registrable(urlsplit(url_clean).hostname or "") if url_clean else ""

        # 0. Safety check (read-only by default; refuse unapproved commits/checkouts before any network/fallback)
        blocked = check_safe_request(task_clean, url_clean, commit_approved=commit_approved)
        if blocked:
            res = CompassResult(
                status="approval_required",
                answer=None,
                source="approval_required",
                reason=blocked,
                elapsed_s=time.monotonic() - started,
                metadata=notes,
            )
            self._record(site_host, res)
            return res

        key = goal_key(task_clean, url_clean, commit_approved)
        cache: dict = {}
        hint = ""
        fallback_pages: list[Page] = []

        # 1. Exact repeat ($0, zero model calls, live-verified even if page content changed!)
        ptr = self.store.load_pointer(key)
        if ptr and ptr.get("stop_reason"):
            res = CompassResult(
                status="approval_required",
                answer=None,
                source="approval_required",
                reused=True,
                reason=ptr["stop_reason"],
                elapsed_s=time.monotonic() - started,
                metadata=notes,
            )
            self._record(site_host, res)
            return res

        if ptr and ptr.get("skill_id"):
            skill = self.store.load_skill(ptr["skill_id"])
            if skill and skill.get("program"):
                replay = self._execute_skill(
                    effective_goal,
                    skill,
                    params=ptr.get("params") or None,
                    prefetch_urls=ptr.get("urls") or ([url_clean] if url_clean else []),
                    commit_approved=commit_approved,
                    deadline=deadline,
                    cache=cache,
                )
                notes["exact_replay_s"] = round(replay.seconds, 3)
                if replay.needs_approval:
                    res = CompassResult(
                        status="approval_required",
                        answer=None,
                        source="approval_required",
                        reason=f"APPROVAL_REQUIRED: {replay.error or 'action requires user approval'}",
                        elapsed_s=time.monotonic() - started,
                        model_calls=meter.calls,
                        usd=meter.usd,
                        metadata=notes,
                    )
                    self._record(site_host or skill["primary_site"], res)
                    return res
                if replay.has_value and not replay.error:
                    projected = _apply_output_projection(
                        plain(replay.value),
                        key_map=ptr.get("key_map"),
                        format_rules=ptr.get("format_rules"),
                        select_keys=ptr.get("select_keys"),
                        unwrap_key=ptr.get("unwrap_key") or "",
                    )
                    ok, why, ev = verify_live_answer(
                        projected,
                        replay.pages,
                        code=skill["program"],
                        task=effective_goal,
                        skill=skill,
                        filled_params=ptr.get("params") or {},
                        key_map=ptr.get("key_map"),
                        select_keys=ptr.get("select_keys"),
                        unwrap_key=ptr.get("unwrap_key") or "",
                    )
                    if ok:
                        self.store.mark_skill_used(skill["skill_id"])
                        final_ans = _unwrap_single_answer(projected, task=task_clean)
                        res = CompassResult(
                            status="verified",
                            answer=final_ans,
                            source="exact_replay",
                            reused=True,
                            skill_id=skill["skill_id"],
                            evidence=ev,
                            elapsed_s=time.monotonic() - started,
                            model_calls=meter.calls,
                            usd=meter.usd,
                            metadata=notes,
                        )
                        self._record(site_host or skill["primary_site"], res)
                        return res
                    notes["exact_replay_reject"] = why
                else:
                    notes["exact_replay_error"] = (replay.error or "no value")[:240]
                self.store.mark_skill_failure(skill["skill_id"])
                hint += f"\n\nPrevious skill failed on exact repeat ({notes.get('exact_replay_error') or notes.get('exact_replay_reject')}):\n```python\n{skill['program'][:3000]}\n```"

        # 2. Per-site parameterised skill router (reworded & sibling tasks)
        skill_res, route_hint, fb_pages = self._try_site_skill(
            task_clean,
            url_clean,
            effective_goal,
            key,
            commit_approved=commit_approved,
            deadline=deadline,
            cache=cache,
            meter=meter,
            started=started,
            notes=notes,
        )
        if skill_res is not None:
            self._record(site_host or (skill_res.metadata.get("primary_site") or ""), skill_res)
            return skill_res
        if route_hint:
            hint += route_hint
        if fb_pages:
            fallback_pages.extend(fb_pages)

        # 3. Read the answer off the live page now, and write the reusable skill in the background afterwards
        t_quick = time.monotonic()
        quick = self._quick_answer(
            task_clean, url_clean, effective_goal, extra_pages=fallback_pages, commit_approved=commit_approved,
            deadline=deadline, cache=cache, meter=meter, notes=notes,
        )
        notes["quick_s"] = round(time.monotonic() - t_quick, 3)
        if quick.answer:
            res = CompassResult(
                status="verified",
                answer=quick.answer,
                source="live_read",
                evidence=quick.evidence,
                elapsed_s=time.monotonic() - started,
                model_calls=meter.calls,
                usd=meter.usd,
                metadata=notes,
            )
            self._finish(
                res, site_host, learn, task_clean, url_clean, effective_goal, key, pages=quick.pages,
                urls=[e.url for e in quick.evidence], hint=hint, commit_approved=commit_approved, cache=cache, meter=meter,
            )
            return res

        # 4. Questions that need working out rather than reading (or no fallback): one solver writes and runs the skill
        if not fallback or quick.why in ("compute", "error"):
            t_cold = time.monotonic()
            cold_res, _ = self._cold_solve(
                task_clean,
                url_clean,
                effective_goal,
                key,
                hint=hint,
                extra_pages=quick.pages or fallback_pages,
                commit_approved=commit_approved,
                learn=learn,
                deadline=deadline,
                cache=cache,
                meter=meter,
                started=started,
                notes=notes,
            )
            notes["cold_s"] = round(time.monotonic() - t_cold, 3)
            if cold_res is not None:
                self._record(site_host or (cold_res.metadata.get("primary_site") or ""), cold_res)
                return cold_res

        # 5. Automatic fallback to stock Browser Use (when Compass is unsure)
        if not fallback:
            res = CompassResult(
                status="unsure",
                answer=None,
                source="unsure",
                reason=notes.get("cold_failure") or "compass unsure",
                elapsed_s=time.monotonic() - started,
                model_calls=meter.calls,
                usd=meter.usd,
                metadata=notes,
            )
            self._record(site_host, res)
            return res

        bu_left = max(20.0, deadline - time.monotonic())
        visited_so_far: list[str] = []
        for cand in [url_clean, *(p.url for p in (quick.pages or fallback_pages) if getattr(p, "url", ""))]:
            if cand and cand.startswith(("http://", "https://")) and cand not in visited_so_far:
                visited_so_far.append(cand)
        handoff = HandoffContext(
            start_url=url_clean,
            current_url=visited_so_far[-1] if visited_so_far else "",
            visited_urls=visited_so_far,
            reason=str(notes.get("cold_failure") or quick.why or "compass unsure"),
            remaining_s=bu_left,
            untrusted_hint=True,
        )
        notes["fallback_triggered"] = True
        notes["handoff"] = handoff.to_dict()
        if fallback_runner is not None:
            import inspect
            accepts_handoff = False
            with contextlib.suppress(TypeError, ValueError):
                sig = inspect.signature(fallback_runner)
                accepts_handoff = any(
                    p.name == "handoff" or p.kind == inspect.Parameter.VAR_KEYWORD
                    for p in sig.parameters.values()
                )
            if accepts_handoff:
                fb = fallback_runner(task_clean, url_clean, timeout_s=bu_left, handoff=handoff)
            else:
                fb = fallback_runner(task_clean, url_clean, timeout_s=bu_left)
        else:
            fb = run_browser_use_sync(
                task_clean,
                url_clean,
                model=self.model,
                effort=self.effort,
                api_key=self.api_key,
                ledger=self.ledger,
                timeout_s=bu_left,
                headless=self.headless,
                handoff=handoff,
                tag="compass_fallback",
            )
        fb = validate_fallback_outcome(fb, start_url=url_clean)
        meter.add(calls=fb.model_calls, usd=fb.usd)
        notes["fallback_s"] = round(fb.elapsed_s, 3)
        notes["fallback_steps"] = fb.steps
        if fb.error:
            notes["fallback_error"] = fb.error[:300]

        if fb.invalid:
            notes["invalid_run"] = fb.invalid_reason
            res = CompassResult(
                status="invalid_run",
                answer=None,
                source="invalid_run",
                reason=f"INVALID_RUN: {fb.invalid_reason}",
                elapsed_s=time.monotonic() - started,
                model_calls=meter.calls,
                usd=meter.usd,
                metadata=notes,
            )
            self._record(site_host, res)
            return res

        if not fb.ok or not fb.answer:
            res = CompassResult(
                status="unsure",
                answer=None,
                source="unsure",
                reason=fb.error or notes.get("cold_failure") or "fallback did not produce an answer",
                elapsed_s=time.monotonic() - started,
                model_calls=meter.calls,
                usd=meter.usd,
                metadata=notes,
            )
            self._record(site_host, res)
            return res

        ev = []
        if fb.final_url:
            ev.append(
                PageEvidence(
                    url=fb.final_url,
                    title="",
                    status=200,
                    opened_with="browser_use",
                    snippet=squash(fb.answer)[:240],
                    captured_at=time.time(),
                )
            )
        res = CompassResult(
            status="fallback",
            answer=fb.answer,
            source="browser_use_fallback",
            evidence=ev,
            elapsed_s=time.monotonic() - started,
            model_calls=meter.calls,
            usd=meter.usd,
            metadata=notes,
        )
        self._finish(
            res, site_host, learn, task_clean, url_clean, effective_goal, key, pages=[],
            urls=fb.visited_urls[-3:], hint=hint, commit_approved=commit_approved, cache=cache, meter=meter,
        )
        return res

    # ---- Step 3: Answer now, learn afterwards ------------------------------------------------------------------

    def act(
        self,
        task: str,
        start_url: str = "",
        *,
        commit_approved: bool = False,
        fallback: bool = True,
        learn: bool = True,
        max_time_s: float = 180.0,
        fallback_runner: Callable[..., FallbackOutcome] | None = None,
        effort: str = "low",
        trace_dir: str | os.PathLike | None = None,
        session: str = "",
        confirm: Callable[[dict[str, Any]], bool] | None = None,
        enable_vision: bool = False,
        download_dir: str | os.PathLike | None = None,
        picture: str | os.PathLike | None = None,
    ) -> CompassResult:
        """Do something on a site (click, type, choose), check every step, and remember the route.

        A repeat runs the saved steps with no model call; each step checks it is on the recorded page, that its
        target is the one recorded, and that the page changed as recorded. Anything a step would send (a form
        submission, a write) is refused unless ``commit_approved``. See ``compass.actions``.

        ``session``: the name of a saved sign-in for this site (``compass login``). The run starts signed in, its routes
        are kept apart from everyone else's, and it never falls back to Browser Use.

        ``confirm``: called before each step that commits to something (buy, pay, post, send, delete, book) with what it
        is; only ``True`` lets it go ahead. Ordinary sends (signing in, adding to a cart) then need no approval. A saved
        route is asked about once, before it starts. ``commit_approved=True`` without ``confirm`` approves everything.

        ``download_dir``: keep the files the run downloads in this folder; ``metadata["downloads"]`` then gives their paths.
        Without it they are read and then deleted.

        ``picture``: save the page that shows the answer to this file (.png, .jpg or .pdf); ``metadata["picture"]`` is its path.
        """
        from compass.act_runner import ActionRunner

        return ActionRunner(self, effort=effort, trace_dir=trace_dir, enable_vision=enable_vision, download_dir=download_dir,
                            picture=picture).run(
            task, start_url, commit_approved=commit_approved, fallback=fallback, learn=learn, max_time_s=max_time_s,
            fallback_runner=fallback_runner, session=session, confirm=confirm,
        )

    def act_each(self, task: str, things: Any, start_url: str = "", *, at_once: int = 3, saved_only: bool = False,
                 total_s: float = 1800.0, session: str = "", **how: Any) -> list[CompassResult]:
        """The same task for many things: ``act_each("... tell me the price of {product}", ["Kettle", "Toaster"], url)``.

        The first one finds the way (or a saved route does); the others go it, ``at_once`` of them at a time (at most 5).
        One result for each different thing, in order, with ``metadata["thing"]``. ``things`` are strings, or dicts when the
        task has several gaps. It only reads: a step that would send, buy or change something is refused.

        ``saved_only``: go by a saved route alone, with no model call. ``total_s``: things not begun by then come back as
        ``skipped``. ``session``: a saved sign-in; then one at a time. Also ``max_time_s`` (for each), ``effort``, ``learn``.
        """
        from compass import each

        return each.run(self, task, things, start_url, at_once=at_once, saved_only=saved_only, total_s=total_s, session=session, **how)

    def watch(self, task: str, start_url: str = "", **how: Any):
        """Look again every so often and give each new answer. See ``compass.watching.watch``."""
        from compass import watching

        return watching.watch(self, task, start_url, **how)

    def session(
        self,
        start_url: str,
        *,
        commit_approved: bool = False,
        session: str = "",
        expected_account: str = "",
        confirm: Callable[[dict[str, Any]], bool] | None = None,
        effort: str = "low",
        max_turns: int = 12,
        max_time_s: float = 600.0,
        trace_dir: str | os.PathLike | None = None,
        download_dir: str | os.PathLike | None = None,
        enable_vision: bool = False,
    ):
        """Open a stateful multi-turn browser session that keeps live filters, tabs, downloads, and turn memory
        across follow-up ``act()`` calls without restarting from the start page."""
        from compass.act_runner import LiveActionSession

        return LiveActionSession(
            self,
            start_url,
            commit_approved=commit_approved,
            session=session,
            expected_account=expected_account,
            confirm=confirm,
            effort=effort,
            max_turns=max_turns,
            max_time_s=max_time_s,
            trace_dir=trace_dir,
            download_dir=download_dir,
            enable_vision=enable_vision,
        )

    def _quick_answer(
        self,
        task: str,
        start_url: str,
        effective_goal: str,
        *,
        extra_pages: list[Page],
        commit_approved: bool,
        deadline: float,
        cache: dict,
        meter: _Meter,
        notes: dict[str, Any],
    ) -> QuickAnswer:
        if commit_approved or _EXPLICIT_JSON_RE.search(task):
            return QuickAnswer(why="compute")
        web = Web(effective_goal, choice=self.browser, deadline=deadline, cache=cache, read_only=True)

        def ask(messages: list[dict[str, str]], effort: str, end: float) -> dict[str, Any]:
            reply = self._call_llm(
                meter, system=QUICK_SYSTEM, messages=messages, max_out=3000, effort=effort,
                tag="compass_quick", deadline=end, json_schema=QUICK_SCHEMA, schema_name="quick_step",
            )
            return reply.get("json") or json.loads(reply.get("text") or "{}")

        begun = time.monotonic()
        try:
            got = quick_answer(
                ask, web, task, start_url, effective_goal, known_pages=extra_pages, first_urls=(notes.get("route") or {}).get("open_urls") or [],
                effort=self.quick_effort, deadline=min(deadline, begun + 30.0),
            )
        except (BudgetExceeded, AuthenticationError):
            raise
        except Exception as exc:  # noqa: BLE001
            notes["quick_error"] = f"{type(exc).__name__}: {exc}"[:200]
            got = QuickAnswer(pages=list(web.opened), why="error")
        notes["quick"] = {"s": round(time.monotonic() - begun, 2), "turns": got.turns, "model_s": got.model_s, "why": got.why, "opened": [p.url for p in got.pages][:8]}
        threading.Thread(target=web.close, daemon=True).start()
        return got

    def _finish(self, res: CompassResult, site: str, learn: bool, task: str, start_url: str, goal: str, key: str, *, meter: _Meter, **kw: Any) -> None:
        """Record the run. When learning, do it on a thread so the caller has the answer already; `res` is updated in place."""
        if not learn:
            self._record(site, res)
            return

        def work() -> None:
            begun = time.monotonic()
            try:
                res.skill_id = self._learn(task, start_url, goal, key, answer=res.answer, deadline=begun + 60.0, meter=meter, notes=res.metadata, **kw)
                res.learned = bool(res.skill_id)
            except Exception as exc:  # noqa: BLE001 - the answer is already out; a failed lesson only costs the next visit
                res.metadata["learn_error"] = f"{type(exc).__name__}: {exc}"[:200]
            res.metadata["learn_s"] = round(time.monotonic() - begun, 2)
            res.metadata["learn_usd"] = round(meter.usd - res.usd, 6)
            res.model_calls, res.usd = meter.calls, meter.usd
            self._record(site, res)

        t = threading.Thread(target=work, name="compass-learn")
        self._learners = [x for x in self._learners if x.is_alive()] + [t]
        _LEARNERS.add(t)
        t.start()

    def wait_learning(self, timeout: float | None = None) -> None:
        """Block until every skill being written in the background is saved (or has failed)."""
        end = None if timeout is None else time.monotonic() + timeout
        for t in list(self._learners):
            t.join(None if end is None else max(0.0, end - time.monotonic()))

    # ---- Step 2: Site skill routing & replay -------------------------------------------------------------------

    def _try_site_skill(
        self,
        task: str,
        start_url: str,
        effective_goal: str,
        key: str,
        *,
        commit_approved: bool,
        deadline: float,
        cache: dict,
        meter: _Meter,
        started: float,
        notes: dict[str, Any],
    ) -> tuple[CompassResult | None, str, list[Page]]:
        urls = list(dict.fromkeys(([start_url] if start_url else []) + goal_urls(task)[:6]))
        sites = {registrable(urlsplit(u).hostname or "") for u in urls if u}
        candidates = self.store.candidates(task, sites, start_url=start_url, most=8)
        if not candidates:
            return None, "", []

        # Fast-path: zero-LLM deterministic parameterised template match (0 calls, $0, live-verified)
        for sk in candidates:
            tpl_params = _match_skill_template(task, sk, start_url=start_url)
            if tpl_params is None:
                continue
            is_sibling = params_differ(tpl_params, sk.get("example_params"))
            replay = self._execute_skill(
                effective_goal,
                sk,
                params=tpl_params,
                prefetch_urls=[] if is_sibling else (sk.get("urls") or []),
                commit_approved=commit_approved,
                deadline=deadline,
                cache=cache,
            )
            notes["template_replay_s"] = round(replay.seconds, 3)
            if replay.needs_approval:
                return (
                    CompassResult(
                        status="approval_required",
                        answer=None,
                        source="approval_required",
                        reason=f"APPROVAL_REQUIRED: {replay.error or 'action requires user approval'}",
                        elapsed_s=time.monotonic() - started,
                        model_calls=meter.calls,
                        usd=meter.usd,
                        metadata=notes,
                    ),
                    "",
                    [],
                )
            if replay.has_value and not replay.error:
                projected = _apply_output_projection(plain(replay.value))
                ok, reject, ev = verify_live_answer(
                    projected,
                    replay.pages,
                    code=sk["program"],
                    task=effective_goal,
                    skill=sk,
                    filled_params=tpl_params,
                )
                if ok:
                    self.store.mark_skill_used(sk["skill_id"])
                    live_pages = [p for p in replay.pages if p.status < 400]
                    entry_urls = _shallow_urls(start_url, live_pages)
                    self.store.save_pointer(
                        key,
                        skill_id=sk["skill_id"],
                        params=tpl_params,
                        urls=entry_urls,
                        wait_for={p.asked: p.wait_for for p in live_pages if p.wait_for and p.asked in entry_urls},
                        needs_browser=sorted({p.asked for p in live_pages if p.rendered and p.asked in entry_urls}),
                        sites=sk.get("sites") or [],
                    )
                    notes["primary_site"] = sk["primary_site"]
                    notes["filled_params"] = tpl_params
                    notes["route"] = {"decision": "template_replay", "skill_id": sk["skill_id"]}
                    final_ans = _unwrap_single_answer(projected, task=task)
                    return (
                        CompassResult(
                            status="verified",
                            answer=final_ans,
                            source="sibling_replay" if is_sibling else "reworded_replay",
                            reused=True,
                            skill_id=sk["skill_id"],
                            evidence=ev,
                            elapsed_s=time.monotonic() - started,
                            model_calls=meter.calls,
                            usd=meter.usd,
                            metadata=notes,
                        ),
                        "",
                        [],
                    )
                notes["template_replay_reject"] = reject
            else:
                notes["template_replay_error"] = (replay.error or "no value")[:240]
            # If template replay didn't verify, fall through cleanly to LLM router / cold solve.

        # Prefetch start/entry URLs concurrently with the 1-call router
        prefetch_urls = list(urls)
        if not prefetch_urls:
            prefetch_urls = list(candidates[0].get("urls") or [])[:2]
        prefetch_web: Web | None = None
        prefetch_threads: list[threading.Thread] = []
        if prefetch_urls:
            top_browser = set(candidates[0].get("needs_browser") or ())
            top_wait = candidates[0].get("wait_for") or {}
            prefetch_web = Web(
                effective_goal,
                choice=self.browser,
                commit_approved=commit_approved,
                deadline=deadline,
                cache=cache,
                needs_browser=top_browser,
                read_only=True,
            )
            for u in prefetch_urls[:4]:
                t = threading.Thread(
                    target=_quiet,
                    args=(prefetch_web.get, u, u in top_browser, top_wait.get(u, "")),
                    daemon=True,
                )
                t.start()
                prefetch_threads.append(t)

        # Single strict-schema router call
        raw_decision = None
        try:
            reply = self._call_llm(
                meter,
                system=ROUTE_SYSTEM,
                messages=[{"role": "user", "content": _build_route_prompt(task, start_url, candidates)}],
                max_out=450,
                effort=self.route_effort,
                tag="compass_route",
                deadline=deadline,
                json_schema=ROUTE_SCHEMA,
                schema_name="route_decision",
            )
            raw_decision = reply.get("json")
            if raw_decision is None and reply.get("text"):
                raw_decision = json.loads(reply["text"])
        except (BudgetExceeded, AuthenticationError):
            raise
        except Exception as exc:  # noqa: BLE001
            notes["route_error"] = f"{type(exc).__name__}: {exc}"[:200]
            raw_decision = None

        skill, filled, key_map, fmt_rules, select_keys, unwrap_key, reason = _parse_route_decision(raw_decision, candidates)
        notes["route"] = {
            "candidates": len(candidates),
            "decision": (raw_decision or {}).get("decision") if isinstance(raw_decision, dict) else "error",
            "skill_id": skill["skill_id"] if skill else "",
            "reason": reason,
            "open_urls": [str(u) for u in (raw_decision or {}).get("open_urls") or []][:3] if isinstance(raw_decision, dict) else [],
        }
        if skill is None:
            fb_pages = list(prefetch_web.opened) if prefetch_web is not None else []
            return None, "", fb_pages

        # C2: Never allow router replay across different start URLs (e.g. /us vs /uk, v1 vs v2 docs)
        sk_start = normalize_start_url(skill.get("start_url") or "")
        cur_start = normalize_start_url(start_url)
        if sk_start and cur_start and sk_start != cur_start:
            notes["route"]["rejected_start_url_mismatch"] = f"{cur_start} != {sk_start}"
            fb_pages = list(prefetch_web.opened) if prefetch_web is not None else []
            return None, "", fb_pages

        # H1: Reject omitted/defaulted params (strings len>=2 AND ints!) that don't appear in the new task or start_url!
        task_ctx = fold(f"{task} {start_url}")
        if skill.get("has_params"):
            ex_params = skill.get("example_params") or {}
            filled_ints = {v for v in filled.values() if isinstance(v, int) and not isinstance(v, bool)}
            for k, v in filled.items():
                is_defaulted = k in ex_params and ex_params[k] == v
                if not _param_mentioned_in_task(
                    v,
                    task_ctx,
                    task_only=task,
                    is_defaulted=is_defaulted,
                    all_filled_ints=filled_ints,
                ):
                    notes["route"]["rejected_param_not_in_task"] = f"{k}={v!r}"
                    fb_pages = list(prefetch_web.opened) if prefetch_web is not None else []
                    return None, "", fb_pages

        is_sibling = params_differ(filled, skill.get("example_params"))
        replay = self._execute_skill(
            effective_goal,
            skill,
            params=filled if skill.get("has_params") else None,
            prefetch_urls=[] if is_sibling else (skill.get("urls") or []),
            commit_approved=commit_approved,
            deadline=deadline,
            cache=cache,
        )
        notes["skill_replay_s"] = round(replay.seconds, 3)
        if replay.needs_approval:
            return (
                CompassResult(
                    status="approval_required",
                    answer=None,
                    source="approval_required",
                    reason=f"APPROVAL_REQUIRED: {replay.error or 'action requires user approval'}",
                    elapsed_s=time.monotonic() - started,
                    model_calls=meter.calls,
                    usd=meter.usd,
                    metadata=notes,
                ),
                "",
                [],
            )
        if not replay.has_value or replay.error:
            self.store.mark_skill_failure(skill["skill_id"])
            notes["skill_replay_error"] = (replay.error or "no value")[:240]
            fb_pages = _unique_pages([*(prefetch_web.opened if prefetch_web else []), *replay.pages])
            hint = (
                f"\n\nA saved site skill ({skill['skill_id']}) matched this task with params={json.dumps(filled)} "
                f"but failed during live replay ({notes['skill_replay_error']}). "
                f"Fix and generalize it cleanly:\n```python\n{skill['program'][:3500]}\n```"
            )
            return None, hint, fb_pages

        projected = _apply_output_projection(
            plain(replay.value),
            key_map=key_map,
            format_rules=fmt_rules,
            select_keys=select_keys,
            unwrap_key=unwrap_key,
        )
        ok, reject, ev = verify_live_answer(
            projected,
            replay.pages,
            code=skill["program"],
            task=effective_goal,
            skill=skill,
            filled_params=filled,
            key_map=key_map,
            select_keys=select_keys,
            unwrap_key=unwrap_key,
        )
        if not ok:
            self.store.mark_skill_failure(skill["skill_id"])
            notes["skill_replay_reject"] = reject
            fb_pages = _unique_pages([*(prefetch_web.opened if prefetch_web else []), *replay.pages])
            hint = (
                f"\n\nA saved site skill ({skill['skill_id']}) returned an unverified result ({reject}) "
                f"for params={json.dumps(filled)}. Fix and generalize it:\n```python\n{skill['program'][:3500]}\n```"
            )
            return None, hint, fb_pages

        # Verified live replay! Save exact pointer (NO answer) & learn new phrasing template if clean.
        self.store.mark_skill_used(skill["skill_id"])
        if skill.get("has_params") and filled and not key_map and not fmt_rules and not select_keys and not unwrap_key:
            new_tpl = _derive_task_template(task, filled)
            if new_tpl:
                self.store.add_skill_template(skill["skill_id"], new_tpl)
        live_pages = [p for p in replay.pages if p.status < 400]
        entry_urls = _shallow_urls(start_url, live_pages)
        self.store.save_pointer(
            key,
            skill_id=skill["skill_id"],
            params=filled,
            key_map=key_map,
            format_rules=fmt_rules,
            select_keys=select_keys,
            unwrap_key=unwrap_key,
            urls=entry_urls,
            wait_for={p.asked: p.wait_for for p in live_pages if p.wait_for and p.asked in entry_urls},
            needs_browser=sorted({p.asked for p in live_pages if p.rendered and p.asked in entry_urls}),
            sites=skill.get("sites") or [],
        )
        notes["primary_site"] = skill["primary_site"]
        notes["filled_params"] = filled
        final_ans = _unwrap_single_answer(projected, task=task)
        return (
            CompassResult(
                status="verified",
                answer=final_ans,
                source="sibling_replay" if is_sibling else "reworded_replay",
                reused=True,
                skill_id=skill["skill_id"],
                evidence=ev,
                elapsed_s=time.monotonic() - started,
                model_calls=meter.calls,
                usd=meter.usd,
                metadata=notes,
            ),
            "",
            [],
        )

    def _execute_skill(
        self,
        effective_goal: str,
        skill: dict[str, Any],
        *,
        params: dict[str, Any] | None,
        prefetch_urls: list[str],
        commit_approved: bool,
        deadline: float,
        cache: dict,
    ) -> progrun.Run:
        web = Web(
            effective_goal,
            choice=self.browser,
            commit_approved=commit_approved,
            deadline=deadline,
            cache=cache,
            needs_browser=skill.get("needs_browser") or (),
            read_only=False,
        )
        # M1: Prefetch into shared `cache` via a separate Web instance so `web.opened`
        # contains ONLY pages that `solve()` actually requested and read.
        wait_map = skill.get("wait_for") or {}
        if prefetch_urls:
            pf_web = Web(
                effective_goal,
                choice=self.browser,
                commit_approved=commit_approved,
                deadline=deadline,
                cache=cache,
                needs_browser=skill.get("needs_browser") or (),
                read_only=True,
            )
            for u in prefetch_urls[:4]:
                threading.Thread(target=_quiet, args=(pf_web.get, u, False, wait_map.get(u, "")), daemon=True).start()
        run = progrun.run(
            skill["program"],
            web,
            timeout_s=min(45.0, max(2.0, deadline - time.monotonic())),
            params=params,
        )
        # C3: Even if generated code caught NeedsApproval, web.refused records interactive refused actions
        # (never passive background page POSTs or scroll feeds).
        if web.refused:
            run.needs_approval = True
            if not run.error:
                run.error = f"blocked unapproved action: {web.refused[0]}"
        run.pages = list(web.opened)
        threading.Thread(target=web.close, daemon=True).start()
        return run

    # ---- Step 3: Single cold solver + lightweight evidence auditor ---------------------------------------------

    def _first_look(self, effective_goal: str, urls: list[str], commit_approved: bool, deadline: float, cache: dict) -> list[Page]:
        if not urls:
            return []
        web = Web(effective_goal, choice=self.browser, commit_approved=commit_approved, deadline=deadline, cache=cache, read_only=True)
        threads = [threading.Thread(target=_quiet, args=(web.get, u), daemon=True) for u in urls[:6]]
        for t in threads:
            t.start()
        end = min(deadline, time.monotonic() + 20.0)
        for t in threads:
            t.join(timeout=max(0.1, end - time.monotonic()))
        order = {u: i for i, u in enumerate(urls)}
        return sorted(web.opened, key=lambda p: order.get(p.asked, 99))

    def _audit_cold_answer(
        self,
        task: str,
        start_url: str,
        code: str,
        answer: Any,
        evidences: list[PageEvidence],
        deadline: float,
        meter: _Meter,
    ) -> tuple[bool, str]:
        ev_text = "\n".join(
            f"- {e.url} (title: {e.title!r}, status: {e.status}): {e.snippet}"
            for e in evidences[:5]
        )
        prompt = (
            f"Task:\n{task}\n\n"
            f"Start URL: {start_url}\n\n"
            f"Extraction code:\n```python\n{code[:3000]}\n```\n\n"
            f"Returned answer:\n{json.dumps(answer, ensure_ascii=False)[:1000]}\n\n"
            f"Live page evidence:\n{ev_text}"
        )
        try:
            reply = self._call_llm(
                meter,
                system=AUDIT_SYSTEM,
                messages=[{"role": "user", "content": prompt}],
                max_out=250,
                effort=self.audit_effort,
                tag="compass_audit",
                deadline=deadline,
                json_schema=AUDIT_SCHEMA,
                schema_name="audit_verdict",
            )
            parsed = reply.get("json") or (json.loads(reply["text"]) if reply.get("text") else {})
            if isinstance(parsed, dict) and str(parsed.get("verdict") or "").lower() == "pass":
                return True, str(parsed.get("reason") or "")
            return False, str((parsed or {}).get("reason") or "auditor marked unsure")
        except (BudgetExceeded, AuthenticationError):
            raise
        except Exception as exc:  # noqa: BLE001
            return False, f"audit error: {type(exc).__name__}"

    def _cold_solve(
        self,
        task: str,
        start_url: str,
        effective_goal: str,
        key: str,
        *,
        hint: str,
        extra_pages: list[Page],
        commit_approved: bool,
        learn: bool,
        deadline: float,
        cache: dict,
        meter: _Meter,
        started: float,
        notes: dict[str, Any],
    ) -> tuple[CompassResult | None, list[Page]]:
        urls = list(dict.fromkeys(([start_url] if start_url else []) + goal_urls(task)[:6]))
        first = _unique_pages([*self._first_look(effective_goal, urls, commit_approved, deadline, cache), *extra_pages])
        sites = {registrable(urlsplit(p.url).hostname or "") for p in first if p.url}
        if start_url:
            s = registrable(urlsplit(start_url).hostname or "")
            if s:
                sites.add(s)

        if not hint and sites:
            for prev in self.store.for_sites(sites, most=2):
                hint += (
                    f"\n\nReference skill previously verified on this site ({prev['summary'][:120]}):\n"
                    f"```python\n{prev['program'][:2500]}\n```"
                )

        room = max(5000, 32000 // max(1, len(first)))
        opening = (
            f"Task:\n{task}\n\n"
            f"Start URL: {start_url or '(see task)'}\n\n"
            f"Pages already opened:\n"
            + ("\n\n".join(digest(p, effective_goal, room) for p in first) or "(none opened yet)")
            + hint
        )
        messages: list[dict[str, str]] = [{"role": "user", "content": opening}]
        opened_all = list(first)
        audit_repairs = 0

        for turn in range(1, self.max_turns + 1):
            if deadline - time.monotonic() < 8.0:
                notes["cold_failure"] = "out of time"
                return None, opened_all
            try:
                reply = self._call_llm(
                    meter,
                    system=SOLVER_SYSTEM,
                    messages=messages,
                    max_out=8000,
                    effort=self.effort,
                    tag="compass_cold",
                    deadline=deadline,
                )
            except (BudgetExceeded, AuthenticationError):
                raise
            except Exception as exc:  # noqa: BLE001
                notes["cold_failure"] = f"{type(exc).__name__}: {exc}"[:240]
                return None, opened_all

            text = str(reply.get("text") or "")
            block = re.search(r"```(?:python|py)?\s*\n(.*?)```", text, re.S)
            if not block:
                stop = re.search(r"\b(APPROVAL_REQUIRED|CANNOT_ANSWER):.*", text, re.S)
                if stop:
                    msg = stop.group(0).strip()[:500]
                    notes["cold_failure"] = msg
                    if msg.startswith("APPROVAL_REQUIRED"):
                        self.store.save_pointer(key, skill_id="", stop_reason="APPROVAL_REQUIRED", sites=sorted(sites))
                        return (
                            CompassResult(
                                status="approval_required",
                                answer=None,
                                source="approval_required",
                                reason=msg,
                                elapsed_s=time.monotonic() - started,
                                model_calls=meter.calls,
                                usd=meter.usd,
                                metadata=notes,
                            ),
                            opened_all,
                        )
                    return None, opened_all
                messages += [{"role": "assistant", "content": text[:1500] or "(empty)"}, {"role": "user", "content": "Reply with one ```python block."}]
                continue

            code = block.group(1)
            web = Web(effective_goal, choice=self.browser, commit_approved=commit_approved, deadline=deadline, cache=cache, read_only=False)
            run = progrun.run(code, web, timeout_s=min(55.0, max(2.0, deadline - time.monotonic())))
            opened_all = _unique_pages([*opened_all, *web.opened])
            threading.Thread(target=web.close, daemon=True).start()

            said = run.printed.strip()
            # C3: Never retry or fall back to unguarded Browser Use when sandbox refused an interactive commit!
            if run.needs_approval or web.refused:
                detail = run.error or (web.refused[0] if web.refused else "action requires user approval")
                msg = f"APPROVAL_REQUIRED: {detail}"
                notes["cold_failure"] = msg
                self.store.save_pointer(key, skill_id="", stop_reason="APPROVAL_REQUIRED", sites=sorted(sites))
                return (
                    CompassResult(
                        status="approval_required",
                        answer=None,
                        source="approval_required",
                        reason=msg,
                        elapsed_s=time.monotonic() - started,
                        model_calls=meter.calls,
                        usd=meter.usd,
                        metadata=notes,
                    ),
                    opened_all,
                )
            if run.error:
                messages += [
                    {"role": "assistant", "content": f"```python\n{code}```"},
                    {"role": "user", "content": f"{said[:5000]}\nERROR {run.error}"},
                ]
                continue

            if run.has_value:
                raw_answer = plain(run.value)
                shown = json.dumps(raw_answer, ensure_ascii=False)[:3000]
                # Check param usage if PARAMS was declared
                try:
                    tree = ast.parse(code)
                    declared_params = _safe_literal_assign(tree, ("PARAMS", "DEFAULT_PARAMS"))
                except SyntaxError:
                    declared_params = {}
                if declared_params and not skill_uses_params(code, list(declared_params.keys())):
                    messages += [
                        {"role": "assistant", "content": f"```python\n{code}```"},
                        {
                            "role": "user",
                            "content": f"{said[:2000]}\nsolve returned {shown}\nNOT ACCEPTED: PARAMS was defined but solve() did not use `params`. Use `params` inside solve() instead of hardcoding.",
                        },
                    ]
                    continue

                ok, why, ev = verify_live_answer(raw_answer, web.opened, code=code, task=effective_goal)
                if not ok:
                    messages += [
                        {"role": "assistant", "content": f"```python\n{code}```"},
                        {"role": "user", "content": f"{said[:2500]}\nsolve returned {shown}\nNOT ACCEPTED: {why}"},
                    ]
                    continue

                # Lightweight single-call evidence audit on cold solve
                audit_ok, audit_reason = self._audit_cold_answer(task, start_url, code, raw_answer, ev, deadline, meter)
                notes["audit"] = {"ok": audit_ok, "reason": audit_reason, "turn": turn}
                if not audit_ok:
                    if audit_repairs < 1 and turn < self.max_turns:
                        audit_repairs += 1
                        messages += [
                            {"role": "assistant", "content": f"```python\n{code}```"},
                            {
                                "role": "user",
                                "content": f"{said[:2500]}\nsolve returned {shown}\nVERIFIER OBJECTION: {audit_reason}. Inspect and fix if wrong.",
                            },
                        ]
                        continue
                    notes["cold_failure"] = f"audit unsure: {audit_reason}"
                    return None, opened_all

                # Verified cold skill! Save to SQLite (NO answer stored!)
                all_sites = sorted(
                    sites
                    | {registrable(urlsplit(p.url).hostname or "") for p in web.opened if p.url}
                    | {registrable(urlsplit(u).hostname or "") for u in urls if u}
                )
                skill_id: str | None = None
                if learn:
                    skill = _extract_skill_record(code, task, start_url, raw_answer, web.opened, all_sites)
                    self.store.save_skill(skill)
                    skill_id = skill["skill_id"]
                    live_pages = [p for p in web.opened if p.status < 400]
                    entry_urls = _shallow_urls(start_url, live_pages)
                    self.store.save_pointer(
                        key,
                        skill_id=skill_id,
                        params=skill["example_params"],
                        urls=entry_urls,
                        wait_for={p.asked: p.wait_for for p in live_pages if p.wait_for and p.asked in entry_urls},
                        needs_browser=sorted({p.asked for p in live_pages if p.rendered and p.asked in entry_urls}),
                        sites=all_sites,
                    )
                    notes["skill_has_params"] = skill["has_params"]
                    notes["primary_site"] = skill["primary_site"]

                final_ans = _unwrap_single_answer(raw_answer, task=task)
                return (
                    CompassResult(
                        status="verified",
                        answer=final_ans,
                        source="cold_skill",
                        reused=False,
                        learned=bool(skill_id),
                        skill_id=skill_id,
                        evidence=ev,
                        elapsed_s=time.monotonic() - started,
                        model_calls=meter.calls,
                        usd=meter.usd,
                        metadata=notes,
                    ),
                    opened_all,
                )

            messages += [
                {"role": "assistant", "content": f"```python\n{code}```"},
                {"role": "user", "content": said[:8000] or "(nothing printed)"},
            ]

        notes["cold_failure"] = "cold solver ran out of turns"
        return None, opened_all

    # ---- Write the reusable skill for an answer already given --------------------------------------------------

    def _learn(
        self,
        task: str,
        start_url: str,
        effective_goal: str,
        key: str,
        *,
        answer: Any,
        pages: list[Page],
        urls: list[str],
        hint: str,
        commit_approved: bool,
        deadline: float,
        cache: dict,
        meter: _Meter,
        notes: dict[str, Any],
    ) -> str | None:
        if not pages:
            pages = self._first_look(effective_goal, list(dict.fromkeys(([start_url] if start_url else []) + urls)), commit_approved, deadline, cache)
        pages = sorted(_unique_pages(pages), key=lambda p: p.url not in urls)[:4]  # the page that held the answer first
        room = max(4000, 24000 // max(1, len(pages)))
        prompt = (
            f"Task:\n{task}\n\n"
            f"Start URL: {start_url}\n"
            f"Pages that led to the answer: {json.dumps(urls[:6])}\n"
            f"Answer found: {json.dumps(answer, ensure_ascii=False)[:1000]}\n\n"
            f"Live page digests:\n"
            + ("\n\n".join(digest(p, effective_goal, room) for p in pages) or "(none)")
            + hint
        )
        messages = [{"role": "user", "content": prompt}]
        for turn in range(1, 4):
            if deadline - time.monotonic() < 8.0:
                notes["learn_failure"] = "out of time"
                return None
            reply = self._call_llm(
                meter, system=LEARN_SYSTEM, messages=messages, max_out=6000, effort=self.learn_effort, tag="compass_learn", deadline=deadline,
            )
            text = str(reply.get("text") or "")
            block = re.search(r"```(?:python|py)?\s*\n(.*?)```", text, re.S)
            if not block:
                notes["learn_failure"] = text[:200]
                return None
            code = block.group(1)
            web = Web(effective_goal, choice=self.browser, commit_approved=commit_approved, deadline=deadline, cache=cache, read_only=False)
            run = progrun.run(code, web, timeout_s=min(30.0, max(2.0, deadline - time.monotonic())))
            threading.Thread(target=web.close, daemon=True).start()
            if run.needs_approval or web.refused:
                notes["learn_failure"] = "needs approval"
                return None
            if run.error or not run.has_value:
                objection = f"{run.printed.strip()[:3000]}\nERROR {run.error or 'solve did not return a value'}"
            else:
                raw_answer = plain(run.value)
                ok, why, _ = verify_live_answer(raw_answer, web.opened, code=code, task=effective_goal)
                objection = "" if ok and _answers_roughly_match(raw_answer, answer) else f"solve returned {raw_answer!r}, which is not {answer!r} or could not be checked. {why}"
                declared = _safe_literal_assign(ast.parse(code), ("PARAMS", "DEFAULT_PARAMS"))
                if not objection and declared and not skill_uses_params(code, list(declared)):
                    objection = "PARAMS is defined but solve() does not read every key from `params`."
            if objection:
                notes["learn_failure"] = objection[-200:]
                messages += [
                    {"role": "assistant", "content": f"```python\n{code}```"},
                    {"role": "user", "content": f"{objection}\nFix the skill and send the whole block again."},
                ]
                continue

            notes.pop("learn_failure", None)
            all_sites = sorted(
                {registrable(urlsplit(p.url).hostname or "") for p in web.opened if p.url}
                | ({registrable(urlsplit(start_url).hostname or "")} if start_url else set())
            )
            skill = _extract_skill_record(code, task, start_url, raw_answer, web.opened, all_sites)
            self.store.save_skill(skill)
            live_pages = [p for p in web.opened if p.status < 400]
            entry_urls = _shallow_urls(start_url, live_pages)
            self.store.save_pointer(
                key,
                skill_id=skill["skill_id"],
                params=skill["example_params"],
                urls=entry_urls,
                wait_for={p.asked: p.wait_for for p in live_pages if p.wait_for and p.asked in entry_urls},
                needs_browser=sorted({p.asked for p in live_pages if p.rendered and p.asked in entry_urls}),
                sites=all_sites,
            )
            notes["primary_site"] = skill["primary_site"]
            notes["learn_turns"] = turn
            return skill["skill_id"]
        return None

    def _record(self, site: str, res: CompassResult) -> None:
        if "diagnostics" not in res.metadata:
            res.metadata["diagnostics"] = build_diagnostics(
                status=res.status,
                source=res.source,
                reason=res.reason or "",
                elapsed_s=res.elapsed_s,
                metadata=res.metadata,
                ok=res.ok,
            )
        self.store.record_run(
            site=site,
            source=res.source,
            status=res.status,
            reused=res.reused,
            learned=res.learned,
            elapsed_s=res.elapsed_s,
            model_calls=res.model_calls,
            usd=res.usd,
        )

    def stats(self) -> dict[str, Any]:
        return self.store.stats()

    def close(self) -> None:
        """Close the store, once any skill still being written in the background is saved."""
        if not any(t.is_alive() for t in self._learners):
            self.store.close()
            return

        def later() -> None:
            self.wait_learning()
            self.store.close()

        t = threading.Thread(target=later, name="compass-close")
        _LEARNERS.add(t)
        t.start()


def start() -> None:
    """Optionally pre-warm worker processes and shared browsers."""
    progrun.warm_up()
    BrowserThread.warm_up()
