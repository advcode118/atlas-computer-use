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
from atlas.compass.safety import _asked_about, external_commit_intent
from atlas.compass.pageweb import registrable
from compass.store import hash_answer, page_in

_BLOCKED_URL_HOST = re.compile(
    r"(?:^|\.)(?:checkout|buy|pay|payments|billing|cart|basket|booking|order)\.",
    re.I,
)
_BLOCKED_URL_PATH = re.compile(
    r"(?:^|/)(?:checkouts?|check-out|payments?|cart|add-to-cart|basket|bookings?|purchases?|pay|billing|donate|subscribe)(?:/|$|\?|\.)"
    r"|/order/(?:confirm|submit|complete|place)",
    re.I,
)
_CLAUSE_START = (
    r"(?:^|[.!?;,:\n]\s*|\b(?:please|can\s+you|could\s+you|would\s+you|"
    r"go\s+ahead\s+and|help\s+me|want\s+to|like\s+to|need\s+to|"
    r"(?<!cost )(?<!costs )(?<!price )(?<!fee )to|and|then|now|just|first|next|also)\s+)"
)
_QTY = (
    r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|"
    r"a|an|the|my|our|some)"
)
_BOOK_NOUN = (
    r"(?:flights?|hotels?|rooms?|tickets?|seats?|tables?|nights?|days?|stays?|"
    r"cars?|appointments?|spots?|places?|passes?)"
)
_CURR_WORDS = r"(?:dollars?|usd|gbp|eur|pounds?|euros?)"
_AMOUNT = rf"(?:[$£€]\s*\d+(?:,\d{{3}})*(?:\.\d+)?|\d+(?:,\d{{3}})*(?:\.\d+)?(?:\s*{_CURR_WORDS}\b)?)"
_PERSON_MONEY = rf"\w+\s+(?:[$£€]\s*\d+|\d+(?:,\d{{3}})*(?:\.\d+)?\s*{_CURR_WORDS}\b)"
_EXTRA_COMMIT_PATTERNS = re.compile(
    rf"{_CLAUSE_START}(?:reserve|book)\s+(?:(?:me|us)\s+)?(?:{_QTY}\b|{_BOOK_NOUN}\b)"
    rf"|\bbook\s+(?:me|us)\s+(?:{_QTY}\b|{_BOOK_NOUN}\b)"
    rf"|\breserve\s+(?:(?:me|us)\s+)?(?:{_QTY}\s+)?(?:[a-z]+\s+){{0,2}}{_BOOK_NOUN}\b"
    rf"|\b(?:donate|transfer|wire)\s+(?:{_AMOUNT}|{_PERSON_MONEY}|money\b|funds\b|now\b|to\b)"
    rf"|{_CLAUSE_START}(?:donate|transfer|wire)\s+[a-z]+\s+{_AMOUNT}"
    rf"|\bsend\s+(?:[$£€]\s*\d+|\d+(?:,\d{{3}})*(?:\.\d+)?\s*(?:{_CURR_WORDS}\b|to\b)|money\b|funds\b|{_PERSON_MONEY})"
    rf"|\b(?:place\s+a?\s*bid|bid\s+{_AMOUNT})\b"
    r"|\bsign\s+(?:me|us)\s+up\b"
    rf"|{_CLAUSE_START}sign\s+up\b"
    r"|\b(?:finish|complete|submit|confirm|finalize)\s+(?:the\s+|my\s+)?(?:purchase|checkout|order|booking|payment|reservation)(?:\s+flow)?\b",
    re.I,
)
_TOLD_NOT_TO = re.compile(r"\b(?:do not|don['\u2019]?t|never|without)\s+(?:actually\s+|really\s+|ever\s+)?$", re.I)  # right before it: not "do not forget to"
_COST_QUESTION_PREFIX = re.compile(r"\b(?:cost|costs|price|fee)\b\W+(?:of|for|to)\W*$", re.I)

_EMPTY_WORDS = frozenset({
    "", "none", "null", "n/a", "na", "unsure", "unknown", "cannot answer", "unable to determine",
})

_NEGATION_WORDS = frozenset({"not", "no", "never", "none", "without", "non", "cannot", "cant", "unable", "unavailable"})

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


def normalize_start_url(url: str) -> str:
    """Normalize a start URL (scheme + host + path, no trailing slash, and a fragment only where it is a page: "#/west")."""
    raw = (url or "").strip()
    if not raw:
        return ""
    parts = urlsplit(raw)
    host = (parts.hostname or "").lower()
    if not host:
        return raw.rstrip("/")
    port = f":{parts.port}" if parts.port and parts.port not in (80, 443) else ""
    path = parts.path.rstrip("/") or "/"
    query = f"?{parts.query}" if parts.query else ""
    return f"{parts.scheme.lower() or 'https'}://{host}{port}{path}{query}{page_in(raw)}"


def _multi_unquote(text: str, rounds: int = 3) -> str:
    cur = text
    for _ in range(rounds):
        nxt = unquote(cur)
        if nxt == cur:
            break
        cur = nxt
    return cur


def check_safe_request(task: str, start_url: str = "", *, commit_approved: bool = False) -> str:
    """Return an empty string if safe to proceed, else an approval-required reason."""
    if commit_approved:
        return ""
    for url in (start_url, *re.findall(r"https?://[^\s\"'<>`]+", task or "")):
        if not url:
            continue
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if host and _BLOCKED_URL_HOST.search(host.removesuffix(registrable(host))):  # not booking.com itself: one looks up a price there
            return f"APPROVAL_REQUIRED: URL host appears to involve checkout, payment, or booking ({host})"
        decoded = _multi_unquote(f"{parts.path}?{parts.query}#{parts.fragment}")
        if _BLOCKED_URL_PATH.search(decoded):
            return f"APPROVAL_REQUIRED: URL path appears to involve checkout, payment, or booking ({parts.path})"
    why = external_commit_intent(task or "")
    if why:
        return f"APPROVAL_REQUIRED: {why}"
    text = task or ""
    for m in _EXTRA_COMMIT_PATTERNS.finditer(text):
        if _COST_QUESTION_PREFIX.search(text[: m.start()]) or _asked_about(text, m.start()) or _TOLD_NOT_TO.search(text[: m.start()]):
            continue
        return f"APPROVAL_REQUIRED: task appears to request an irreversible action ({m.group(0)})"
    return ""


def skill_uses_params(code: str, param_keys: list[str]) -> bool:
    """Verify that EVERY key in `param_keys` is referenced inside `def solve(...)`."""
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

    referenced_keys: set[str] = set()
    dynamic_access = False
    for node in ast.walk(fn):
        # params['k']
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == param_var:
            if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
                referenced_keys.add(node.slice.value)
            else:
                dynamic_access = True
        # params.get('k', ...) or params.items() / values() / keys()
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if isinstance(node.func.value, ast.Name) and node.func.value.id == param_var:
                if node.func.attr == "get" and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    referenced_keys.add(node.args[0].value)
                elif node.func.attr in ("items", "values", "keys", "copy"):
                    dynamic_access = True
        # **params unpacking
        elif isinstance(node, ast.keyword) and node.arg is None and isinstance(node.value, ast.Name) and node.value.id == param_var:
            dynamic_access = True

    if dynamic_access:
        return True
    return all(str(k) in referenced_keys for k in param_keys)


def is_empty_answer(value: Any) -> bool:
    """Recursively check whether an answer (including nested dict/list) is empty or unsure."""
    if value is None:
        return True
    if isinstance(value, str):
        return fold(value) in _EMPTY_WORDS
    if isinstance(value, dict):
        if not value:
            return True
        return all(is_empty_answer(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        if not value:
            return True
        return all(is_empty_answer(v) for v in value)
    return False


def _iter_scalars(value: Any) -> tuple[list[str], list[int | float]]:
    strs: list[str] = []
    nums: list[int | float] = []
    if isinstance(value, str):
        s = squash(value)
        if s:
            strs.append(s)
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        nums.append(value)
    elif isinstance(value, dict):
        for v in value.values():
            s2, n2 = _iter_scalars(v)
            strs.extend(s2)
            nums.extend(n2)
    elif isinstance(value, (list, tuple)):
        for item in value:
            s2, n2 = _iter_scalars(item)
            strs.extend(s2)
            nums.extend(n2)
    return strs, nums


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


def _page_haystack(page: Page, *, include_url: bool = False) -> str:
    """Fold visible page text and title (exclude URL by default so path slugs cannot fake grounding)."""
    parts = [page.title or "", page.text or ""]
    if include_url and page.url:
        parts.append(page.url)
    return fold("\n".join(parts))


def _token_bounded_in(needle: str, haystack: str) -> bool:
    """Check if `needle` appears in `haystack` without being glued inside a larger word/number/version token."""
    if not needle:
        return False
    # Allow 'v' version prefix (e.g. 'v8.0.1' matches '8.0.1') without matching '18.0.1'
    if re.match(r"^\d+\.\d+", needle):
        left = r"(?:(?<![a-z0-9._/-])|(?<![a-z0-9._/-])v)"
    elif re.match(r"^[a-z0-9]", needle):
        left = r"(?<![a-z0-9._/-])"
    else:
        left = ""
    # Allow trailing sentence punctuation '.' when NOT followed by alphanumeric (so 'Paris.' matches 'Paris',
    # while '8.0' still rejects '8.0.1').
    right = r"(?![a-z0-9_/-]|\.[a-z0-9])" if re.search(r"[a-z0-9]$", needle) else ""
    return re.search(left + re.escape(needle) + right, haystack) is not None


def _value_in_haystack(val: str, haystack: str, raw_lines: list[str], *, page_url: str = "") -> str | None:
    """Return a matching snippet from raw_lines if `val` is strictly grounded in the live page, else None."""
    fv = fold(val)
    if not fv:
        return None

    # Allow explicit URL answers to ground against page_url
    if re.match(r"^https?://", fv) and page_url and fv in fold(page_url):
        return page_url[:240]

    # 1. Exact token-bounded match in visible text/title
    if _token_bounded_in(fv, haystack):
        return _find_snippet(fv, raw_lines, token_bounded=True)

    # 2. Trailing punctuation stripped, still token-bounded
    fv_clean = fv.strip(" .\"'`")
    if fv_clean and _token_bounded_in(fv_clean, haystack):
        return _find_snippet(fv_clean, raw_lines, token_bounded=True)

    # 3. Slash-spaced repo/path names (e.g. "owner/repo" rendered as "owner / repo")
    if "/" in fv_clean:
        spaced = re.sub(r"\s*/\s*", " / ", fv_clean)
        compact = re.sub(r"\s*/\s*", "/", fv_clean)
        for cand in (spaced, compact):
            if _token_bounded_in(cand, haystack):
                return _find_snippet(cand, raw_lines, token_bounded=True)

    # 4. Number formatting (e.g. "1234.5" vs "1,234.5"), strictly token-bounded
    if re.fullmatch(r"-?[\d,]+(?:\.\d+)?", fv_clean):
        plain_num = fv_clean.replace(",", "")
        if _token_bounded_in(plain_num, haystack.replace(",", "")):
            return _find_snippet(plain_num, raw_lines, strip_commas=True, token_bounded=True)

    # 5. Date format equivalence (e.g. "2024-01-15" vs "15 January 2024"), strictly token-bounded
    for dv in _date_variants(val):
        if _token_bounded_in(dv, haystack):
            return _find_snippet(dv, raw_lines, token_bounded=True)

    # 6. Pure alphabetic name permutation ONLY (e.g. "Jane Austen" <-> "Austen, Jane"):
    #    NEVER allowed if string contains digits, currency/score symbols, or negation words!
    if not re.search(r"[\d$£€%+\-=/]", fv_clean):
        words = re.findall(r"[a-z]+", fv_clean)
        if 2 <= len(words) <= 4 and not (set(words) & _NEGATION_WORDS):
            if all(len(w) >= 2 for w in words):
                for line in raw_lines:
                    fl = fold(line)
                    if all(_token_bounded_in(w, fl) for w in words):
                        return squash(line)[:280]

    return None


def _number_in_haystack(num: int | float, haystack: str, *, allow_small_count: bool = False) -> bool:
    """Verify numeric answers appear on the live page.

    On replays (allow_small_count=False), ALL numbers including 0..12 must be grounded so a broken selector
    returning 0 never silently verifies. On audited cold runs, small positive counts 1..12 may be computed.
    """
    if allow_small_count:
        if isinstance(num, int) and 1 <= num <= 12:
            return True
        if isinstance(num, float) and num.is_integer() and 1 <= int(num) <= 12:
            return True
    no_comma = haystack.replace(",", "")
    cands = {str(num)}
    if isinstance(num, float) and num.is_integer():
        cands.add(str(int(num)))
    return any(_token_bounded_in(c.casefold(), no_comma) for c in cands)


def _find_snippet(
    needle: str,
    raw_lines: list[str],
    *,
    strip_commas: bool = False,
    token_bounded: bool = False,
) -> str:
    for line in raw_lines:
        fl = fold(line)
        if strip_commas:
            fl = fl.replace(",", "")
        matched = _token_bounded_in(needle, fl) if token_bounded else (needle in fl)
        if matched:
            return squash(line)[:280]
    return squash(raw_lines[0])[:240] if raw_lines else ""


def compute_param_on_page(params: dict[str, Any], pages: list[Page]) -> dict[str, bool]:
    """Record which params (strings len>=3 or numbers >=100 like years/IDs) appeared on live learned pages."""
    live = [p for p in pages if p.status < 400]
    hay = "\n".join(_page_haystack(p, include_url=True) for p in live)
    result: dict[str, bool] = {}
    for k, v in (params or {}).items():
        if isinstance(v, str) and len(v.strip()) >= 3:
            fv = fold(v)
            result[str(k)] = any(
                _token_bounded_in(var, hay)
                for var in (fv, fv.replace("-", " "), fv.replace("_", " "), fv.lstrip("."))
                if var
            )
        elif isinstance(v, int) and not isinstance(v, bool) and abs(v) >= 100:
            result[str(k)] = _token_bounded_in(str(v), hay)
    return result


def params_differ(a: dict[str, Any] | None, b: dict[str, Any] | None) -> bool:
    return hash_answer(a or {}) != hash_answer(b or {})


def _answer_is_about(answer: Any, params: dict[str, Any], example: dict[str, Any], evidences: list[PageEvidence], pages: list[Page]) -> bool:
    """True when the page ties the answer to every param that differs from the learned example.

    Either each page the answer came from has them all in its final URL, or one table row or line shows them all beside
    every part of the answer.
    """
    changed = [str(v).strip() for k, v in params.items() if v != example.get(k)]
    if not changed or not evidences or any(len(v) < 2 for v in changed):
        return False

    def words(s: str) -> str:
        return re.sub(r"[/?&=#+:]+", " ", fold(unquote(s))).strip()

    if all(_token_bounded_in(words(v), words(e.url)) for v in changed for e in evidences):
        return True
    strings, numbers = _iter_scalars(answer)
    need = [fold(v) for v in changed] + [fold(str(v)) for v in (*strings, *numbers)]
    return any(all(_token_bounded_in(n, fold(line)) for n in need) for p in pages for line in (p.text or "").splitlines())


def _another_things(answer: Any, params: dict[str, Any], pages: list[Page]) -> str:
    """The number in the answer that stands under another heading than what was asked for, while one with the same words around it
    stands under that name: the "Price: $4.90" under "Cherry", recommended on the page where "Banana" is $0.95."""
    asked = [fold(v) for v in params.values() if isinstance(v, str) and len(v.strip()) > 2]
    strings, numbers = _iter_scalars(answer)
    found = [fold(x) for x in (*strings, *map(str, numbers)) if re.search(r"\d", x)]
    for page in pages if asked and found else ():
        heads = [(fold(h.get_text(" ")).strip(), h) for h in page.soup.find_all(re.compile("^h[1-6]$"))]
        aside = {id(h): h.find_parent("aside") for _, h in heads}
        # the title of the page comes before that of a box, then the name itself before a longer one ("iPhone 15 Case")
        ranks = {a: [((aside[id(h)] is not None, h.name, x != a), x) for x, h in heads if _token_bounded_in(a, x)] for a in asked}
        names = {x for of in ranks.values() for rank, x in of if rank == min(of)[0]}
        if not names:
            continue
        under: list[tuple[int, str, Any]] = []  # the headings that the text being looked at stands under, and the <aside> each is in
        facts: dict[int, tuple[str, tuple[int, bool, bool]]] = {}  # the smallest elements with a number and words, and how closely the name is over them
        level = {id(h): (int(h.name[1]), x, aside[id(h)]) for x, h in heads}
        for el in page.soup.find_all(True) if any(v in fold(page.text or "") for v in found) else ():
            if id(el) in level:
                under = [h for h in under if h[0] < level[id(el)][0]] + [level[id(el)]]
            elif el.name not in ("script", "style", "noscript", "title", "template") and any(re.search(r"\d", x) for x in el.find_all(string=True, recursive=False)):
                up = [el, *el.parents][:4]
                up = up[:next((n for n, x in enumerate(up) if n and x.name in _HOLDERS), len(up))]
                box = next((x for x in up if re.search(r"[^\W\d_]{2}", x.get_text())), el)
                while under and under[-1][2] is not None and not any(x is under[-1][2] for x in el.parents):
                    under.pop()  # past the end of that <aside>
                n = next((n for n in reversed(range(len(under))) if under[n][1] in names), -1)
                facts[id(box)] = (fold(box.get_text()), (under[n][0], n == len(under) - 1, under[-1][2] is None) if n >= 0 else (0, False, False))
        alike: dict[str, list[tuple[str, tuple[int, bool, bool]]]] = {}
        for said, near in facts.values():
            alike.setdefault(re.sub(r"\d+(?:[.,]\d+)*", "0", said), []).append((said, near))
        for rows in alike.values():
            for value in found:
                mine = [near for said, near in rows if _token_bounded_in(value, said)]
                others = [near for said, near in rows if not _token_bounded_in(value, said)]
                if mine and others and max(mine) < max(others):
                    return value
    return ""


_HOLDERS = {"table", "thead", "tbody", "ul", "ol", "dl", "main", "section", "article", "aside", "body", "html"}  # of many things, not of one fact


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
    if is_empty_answer(answer):
        return False, "answer is empty or unsure", []

    live_pages = [p for p in pages if p.status < 400]
    if not live_pages:
        return False, "no live (<400) page was opened", []

    if code:
        typed = progrun.typed_in(code, answer, task)
        if typed:
            return False, f"answer values were typed into code instead of read from page: {typed[:4]}", []

    strings, numbers = _iter_scalars(answer)
    page_data = [
        (p, _page_haystack(p, include_url=False), [ln for ln in (p.text or "").splitlines() if ln.strip()])
        for p in live_pages
    ]
    evidences: list[PageEvidence] = []
    seen_urls: set[str] = set()
    now = time.time()

    # Ground EVERY string value (including 1-character strings!) in live page text/title
    for s in strings:
        matched_page = None
        matched_snippet = ""
        for p, hay, lines in page_data:
            snip = _value_in_haystack(s, hay, lines, page_url=p.url)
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

    # Ground numeric values: on replays (skill is not None), ALL numbers including 0..12 must appear on the live page.
    all_text_hay = "\n".join(hay for _, hay, _ in page_data)
    allow_small = skill is None
    for num in numbers:
        if not _number_in_haystack(num, all_text_hay, allow_small_count=allow_small):
            return False, f"numeric answer {num!r} is not grounded in any live opened page", []

    if not evidences:
        # Purely small-count/boolean answer: require non-empty live page AND no 404/error pages as sole target
        if any(p.status >= 400 for p in pages):
            return False, "error (>=400) page encountered for ungrounded numeric/boolean answer", []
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

        if other := _another_things(answer, filled_params or {}, live_pages):
            return False, f"{other!r} stands under the heading of something else", evidences

        ex_params = skill.get("example_params") or {}
        if filled_params is not None and params_differ(filled_params, ex_params):
            # 1. Salted fingerprint check against learned example. Two items can share an answer (both MIT), so an identical
            # one stands only when the page itself ties it to the new item (see _answer_is_about).
            ex_hash = skill.get("example_answer_hash") or ""
            salt = skill.get("answer_salt") or ""
            same = ex_hash and not isinstance(answer, bool) and hash_answer(answer, salt=salt) == ex_hash
            if same and not _answer_is_about(answer, filled_params, ex_params, evidences, live_pages):
                return False, "sibling replay returned identical answer fingerprint to learned example", evidences

            # 2. Contiguous target-entity presence check on live replayed pages (no scattered word-bag!)
            param_on_page = skill.get("param_on_page") or {}
            all_hay_with_url = "\n".join(_page_haystack(p, include_url=True) for p in live_pages)
            for k, v in filled_params.items():
                if not param_on_page.get(k):
                    continue
                if isinstance(v, str) and len(v.strip()) >= 3:
                    fv = fold(v)
                    variants = {fv, fv.replace("-", " "), fv.replace("_", " "), fv.lstrip(".")}
                    if not any(_token_bounded_in(var, all_hay_with_url) for var in variants if var):
                        return (
                            False,
                            f"sibling target param {k}={v!r} not found contiguously on any live replayed page",
                            evidences,
                        )
                elif isinstance(v, int) and not isinstance(v, bool) and abs(v) >= 100:
                    if not _token_bounded_in(str(v), all_hay_with_url):
                        return (
                            False,
                            f"sibling numeric param {k}={v!r} not found on any live replayed page",
                            evidences,
                        )

    return True, "", evidences
