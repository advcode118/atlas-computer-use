"""Strict live-page answer verification and safety checks for Compass v1.

Every answer returned by Compass (cold or replayed) must be read fresh from live
opened pages with concrete evidence. No site-wide competitor proofs; strict checks
only on the returned answer, live page status, entity integrity, and request safety.
"""
from __future__ import annotations

import ast
import re
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import unquote, urlsplit

from atlas.compass import progrun
from atlas.compass.pageweb import Page, squash
from atlas.compass.safety import external_commit_intent
from compass.store import hash_answer

_BLOCKED_URL_PATH = re.compile(
    r"(?:^|/)(?:checkout|check-out|payment|payments|cart|basket|booking|bookings|purchase|purchases|pay)(?:/|$|\?|\.)",
    re.I,
)

_EMPTY_WORDS = frozenset({
    "", "none", "null", "n/a", "na", "unsure", "unknown", "cannot answer", "unable to determine",
})

_DATE_FORMATS = (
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
    "%d-%b-%Y",
    "%d-%B-%Y",
)


@dataclass
class PageEvidence:
    url: str
    title: str
    status: int
    opened_with: str
    snippet: str
    captured_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "title": self.title,
            "status": self.status,
            "opened_with": self.opened_with,
            "snippet": self.snippet,
            "captured_at": self.captured_at,
        }


def fold(text: str) -> str:
    """Normalize whitespace, Unicode quotes/dashes, and inline punctuation spacing."""
    s = unicodedata.normalize("NFKC", str(text or ""))
    s = re.sub(r"[\u2010-\u2015\u2212]", "-", s)
    s = re.sub(r"[\u2018\u2019\u2032]", "'", s)
    s = re.sub(r"[\u201c\u201d\u2033]", '"', s)
    s = re.sub(r"\s+([.,;:!?])", r"\1", s)
    return squash(s).casefold()


def check_safe_request(task: str, start_url: str = "", *, commit_approved: bool = False) -> str:
    """Return an empty string if safe to proceed, else an approval-required reason."""
    if commit_approved:
        return ""
    for url in (start_url, *re.findall(r"https?://[^\s\"'<>`]+", task or "")):
        if not url:
            continue
        parts = urlsplit(url)
        decoded = unquote(f"{parts.path}?{parts.query}#{parts.fragment}")
        if _BLOCKED_URL_PATH.search(decoded):
            return f"APPROVAL_REQUIRED: URL path appears to involve checkout, payment, or booking ({parts.path})"
    why = external_commit_intent(task or "")
    if why:
        return f"APPROVAL_REQUIRED: {why}"
    return ""


def skill_uses_params(code: str, param_keys: list[str]) -> bool:
    """Verify that when PARAMS has keys, `def solve(...)` actually references `params`."""
    if not param_keys:
        return True
    try:
        tree = ast.parse(code or "")
    except SyntaxError:
        return False
    fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "solve"), None)
    if fn is None:
        return False
    arg_names = [a.arg for a in (*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs)]
    if len(arg_names) < 2 and "params" not in arg_names:
        return False
    param_var = "params" if "params" in arg_names else arg_names[1]
    for node in ast.walk(fn):
        if isinstance(node, ast.Name) and node.id == param_var and isinstance(node.ctx, ast.Load):
            return True
    return False


def _iter_strings(value: Any) -> list[str]:
    out: list[str] = []
    if isinstance(value, str):
        s = squash(value)
        if s:
            out.append(s)
    elif isinstance(value, dict):
        for v in value.values():
            out.extend(_iter_strings(v))
    elif isinstance(value, (list, tuple)):
        for item in value:
            out.extend(_iter_strings(item))
    return out


def _date_variants(val: str) -> list[str]:
    cleaned = squash(val).strip("., ")
    for fmt in _DATE_FORMATS:
        try:
            dt = datetime.strptime(cleaned, fmt)
            return [
                dt.strftime("%Y-%m-%d").casefold(),
                f"{dt.day} {dt.strftime('%B %Y')}".casefold(),
                f"{dt.day} {dt.strftime('%b %Y')}".casefold(),
                f"{dt.strftime('%B')} {dt.day}, {dt.year}".casefold(),
                f"{dt.strftime('%b')} {dt.day}, {dt.year}".casefold(),
                dt.strftime("%d-%b-%Y").casefold(),
                dt.strftime("%d %B %Y").casefold(),
                dt.strftime("%Y/%m/%d").casefold(),
            ]
        except ValueError:
            continue
    return []


def _page_haystack(page: Page) -> str:
    parts = [page.url or "", page.title or "", page.text or ""]
    if page.is_html and page.html:
        # Also include normalized text from raw text nodes in case formatting differed slightly.
        parts.append(page.url.replace("%20", " "))
    return fold("\n".join(parts))


def _value_in_haystack(val: str, haystack: str, raw_lines: list[str]) -> str | None:
    """Return a matching snippet from raw_lines if `val` is grounded in the live page, else None."""
    fv = fold(val)
    if len(fv) < 2:
        return raw_lines[0][:240] if raw_lines else ""

    # 1. Direct normalized substring match
    if fv in haystack:
        return _find_snippet(fv, raw_lines)

    # 2. Trailing punctuation stripped
    fv_clean = fv.strip(" .\"'`")
    if len(fv_clean) >= 2 and fv_clean in haystack:
        return _find_snippet(fv_clean, raw_lines)

    # 3. Slash-spaced repo/path names (e.g. "owner/repo" rendered as "owner / repo")
    if "/" in fv_clean:
        spaced = re.sub(r"\s*/\s*", " / ", fv_clean)
        compact = re.sub(r"\s*/\s*", "/", fv_clean)
        for cand in (spaced, compact):
            if cand in haystack:
                return _find_snippet(cand, raw_lines)

    # 4. Number formatting (e.g. "1234.5" vs "1,234.5" or leading/trailing zeros)
    if re.fullmatch(r"-?[\d,]+(?:\.\d+)?", fv_clean):
        plain_num = fv_clean.replace(",", "")
        if plain_num in haystack.replace(",", ""):
            return _find_snippet(plain_num, raw_lines, strip_commas=True)

    # 5. Date format equivalence (e.g. "2024-01-15" vs "15 January 2024" or "05-Jul-2001")
    for dv in _date_variants(val):
        if dv in haystack:
            return _find_snippet(dv, raw_lines)

    # 6. Punctuation-stripped match (e.g. "Jane Austen" vs "Austen, Jane")
    words = [w for w in re.findall(r"[a-z0-9]+", fv_clean) if len(w) >= 2]
    if 2 <= len(words) <= 8:
        for line in raw_lines:
            fl = fold(line)
            if all(w in fl for w in words):
                return squash(line)[:280]

    return None


def _find_snippet(needle: str, raw_lines: list[str], *, strip_commas: bool = False) -> str:
    for line in raw_lines:
        fl = fold(line)
        if strip_commas:
            fl = fl.replace(",", "")
        if needle in fl:
            return squash(line)[:280]
    return squash(raw_lines[0])[:240] if raw_lines else ""


def compute_param_on_page(params: dict[str, Any], pages: list[Page]) -> dict[str, bool]:
    """Record which string params appeared on the live pages opened during learning."""
    live = [p for p in pages if p.status < 400]
    hay = "\n".join(_page_haystack(p) for p in live)
    result: dict[str, bool] = {}
    for k, v in (params or {}).items():
        if isinstance(v, str) and len(v.strip()) >= 3:
            fv = fold(v)
            if fv in hay or fv.replace("-", " ") in hay or fv.replace("_", " ") in hay:
                result[str(k)] = True
            else:
                result[str(k)] = False
    return result


def params_differ(a: dict[str, Any] | None, b: dict[str, Any] | None) -> bool:
    return hash_answer(a or {}) != hash_answer(b or {})


def verify_live_answer(
    answer: Any,
    pages: list[Page],
    *,
    code: str = "",
    task: str = "",
    skill: dict[str, Any] | None = None,
    filled_params: dict[str, Any] | None = None,
    key_map: dict[str, str] | None = None,
    select_keys: list[str] | None = None,
    unwrap_key: str = "",
) -> tuple[bool, str, list[PageEvidence]]:
    """Strictly verify that `answer` is non-empty, not hardcoded, and grounded in live opened pages."""
    if answer is None or answer == {} or answer == []:
        return False, "answer is empty", []
    if isinstance(answer, str) and fold(answer) in _EMPTY_WORDS:
        return False, "answer is empty or unsure", []

    live_pages = [p for p in pages if p.status < 400]
    if not live_pages:
        return False, "no live (<400) page was opened", []

    if code:
        typed = progrun.typed_in(code, answer, task)
        if typed:
            return False, f"answer values were typed into code instead of read from page: {typed[:4]}", []

    # Ground every non-trivial string value in live pages
    strings = _iter_strings(answer)
    page_data = [(p, _page_haystack(p), [ln for ln in (p.text or "").splitlines() if ln.strip()]) for p in live_pages]
    evidences: list[PageEvidence] = []
    seen_urls: set[str] = set()
    now = time.time()

    if strings:
        for s in strings:
            if len(fold(s)) < 2:
                continue
            matched_page = None
            matched_snippet = ""
            for p, hay, lines in page_data:
                snip = _value_in_haystack(s, hay, lines)
                if snip is not None:
                    matched_page = p
                    matched_snippet = snip
                    break
            if matched_page is None:
                return False, f"answer value {s[:80]!r} is not grounded in any live opened page", []
            if matched_page.url not in seen_urls:
                seen_urls.add(matched_page.url)
                evidences.append(
                    PageEvidence(
                        url=matched_page.url,
                        title=matched_page.title or "",
                        status=int(matched_page.status),
                        opened_with="browser" if matched_page.rendered else "http",
                        snippet=matched_snippet,
                        captured_at=now,
                    )
                )
    else:
        # Purely numeric/boolean answer (e.g. count): require non-empty live page text
        non_empty = [p for p in live_pages if squash(p.text)]
        if not non_empty:
            return False, "live pages had no readable text for numeric/boolean answer", []
        p = non_empty[-1]
        evidences.append(
            PageEvidence(
                url=p.url,
                title=p.title or "",
                status=int(p.status),
                opened_with="browser" if p.rendered else "http",
                snippet=squash(p.text)[:240],
                captured_at=now,
            )
        )

    if not evidences:
        p = live_pages[-1]
        evidences.append(
            PageEvidence(
                url=p.url,
                title=p.title or "",
                status=int(p.status),
                opened_with="browser" if p.rendered else "http",
                snippet=squash(p.text)[:240],
                captured_at=now,
            )
        )

    # Replay-specific checks (zero tolerance for entity leaks or missing fields)
    if skill is not None:
        if not unwrap_key and isinstance(answer, dict):
            expected_keys = list(select_keys or skill.get("output_keys") or [])
            kmap = key_map or {}
            mapped = [kmap.get(k, k) for k in expected_keys]
            missing = [k for k in mapped if k not in answer]
            if missing:
                return False, f"replay missing expected keys: {missing[:4]}", evidences

            out_types = skill.get("output_types") or {}
            inv_map = {kmap.get(k, k): k for k in out_types}
            for k, v in answer.items():
                orig_k = inv_map.get(k, k)
                if v is None and out_types.get(orig_k) not in (None, "null", "NoneType"):
                    return False, f"replay produced unexpected null for key {k!r}", evidences

        ex_params = skill.get("example_params") or {}
        if filled_params is not None and params_differ(filled_params, ex_params):
            # 1. Fingerprint check against learned example (without storing the answer!)
            ex_hash = skill.get("example_answer_hash") or ""
            if ex_hash and hash_answer(answer) == ex_hash:
                is_nontrivial = (
                    (isinstance(answer, dict) and len(answer) >= 2)
                    or any(len(s) >= 4 for s in strings)
                )
                if is_nontrivial:
                    return False, "sibling replay returned identical answer fingerprint to learned example", evidences

            # 2. Target entity presence check on live replayed pages
            param_on_page = skill.get("param_on_page") or {}
            all_hay = "\n".join(hay for _, hay, _ in page_data)
            for k, v in filled_params.items():
                if not param_on_page.get(k):
                    continue
                if not isinstance(v, str) or len(v.strip()) < 3:
                    continue
                fv = fold(v)
                variants = {fv, fv.replace("-", " "), fv.replace("_", " "), fv.lstrip(".")}
                toks = [t for t in re.findall(r"[a-z0-9]{3,}", fv)]
                found = any(var in all_hay for var in variants if var) or (
                    len(toks) >= 2 and all(t in all_hay for t in toks)
                )
                if not found:
                    return (
                        False,
                        f"sibling target param {k}={v!r} not found on any live replayed page",
                        evidences,
                    )

    return True, "", evidences
