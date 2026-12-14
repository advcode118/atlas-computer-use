"""Versioned native structured-reading candidate verifier for Compass (v2).

Reads real, styled public HTML reference tables and generic ranked lists in a
fresh, anonymous Chromium context with:
  - faithful stylesheet rendering (fails closed if any requested stylesheet fails)
  - broad same-schema competitor discovery (including <td> headers & grouped headers)
    so malformed/hidden same-schema tables NEVER silently disappear
  - exact Chromium CDP backendDOMNodeId <-> Accessibility tree corroboration
    for complete table bindings AND complete ranked-list bindings (including AX ListMarker)
  - one shared rendered-visibility contract across all bound elements: cumulative
    ancestor opacity, WCAG luminance contrast, transform/blend/direction/writing-mode
    checks, overflow clipping, pseudo-element content, centered column alignment,
    and 3-point + pointer-events:none overlay occlusion checks
  - row-order-independent column quantity & unit-dimension classification plus
    pre/post-table, heading, caption, and banner context checks
  - TWO complete, independently captured binding snapshots across a bounded settle
    window (zero trust in mutable page globals)
  - explicit separation of route_volatility, page personalization, and one-shot
    ranked-list policy (never substituting a synthetic URL)

Zero model calls, zero Browser Use fallback, zero answer caching or replay.
Leaves the quarantined legacy verifier (`table_evidence.RENDERED_PROOF_APPROVED`)
completely untouched.
"""
from __future__ import annotations

import hashlib
import re
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from html import unescape
from typing import Any, Literal
from urllib.parse import urlsplit

from .connector import _blocked_url
from .pagedoc import squash
from .pageweb import BrowserThread, Web, _placeholder_line, public_addresses
from .safety import external_commit_intent
from .table_query import _UNSUPPORTED_WORDS, TableQuery, parse_table_query
from .volatility import _FOR_YOU, _HIGH_PAGE, volatility

__all__ = [
    "LookupTrace",
    "NativeLookupResult",
    "RankedBinding",
    "TableBinding",
    "VerifiedBinding",
    "is_personalized_page",
    "native_lookup",
    "parse_strict_lookup_query",
]

_MAX_DOC_BYTES = 4_000_000
_MAX_CELL_CHARS = 2_048
_MAX_HEADER_CHARS = 256
_SETTLE_MS = 150
_RESOURCE_POLICY = "same-origin-scripts+all-public-css"

_RANK_KEYS = frozenset({"rank", "position", "#"})
_TITLE_FIELDS = frozenset({"title", "name", "headline"})

_MONEY_HEADER = re.compile(
    r"\b(?:price|pricing|cost|amount|fee|fare|msrp|tariff|rate|salary|budget|revenue)\b",
    re.I,
)
_MEASURE_HEADER = re.compile(
    r"\b(?:mass|weight|length|height|width|depth|distance|volume|area|speed|velocity|"
    r"power|energy|temp|temperature|duration|latency|size|capacity|frequency|bandwidth)\b",
    re.I,
)
_HEADER_UNIT_PAREN = re.compile(
    r"\(\s*([$\u00a3\u20ac\u00a5]|USD|EUR|GBP|CAD|AUD|JPY|%|MW|mW|kW|GW|kg|g|mg|km|m|cm|mm|ms|s|Hz|kHz|MHz|GHz|KB|MB|GB|TB)\s*\)"
)
_HEADER_UNIT_BARE = re.compile(
    r"(?:^|\s)([$\u00a3\u20ac\u00a5]|USD|EUR|GBP|CAD|AUD|JPY|MW|mW|kW|GW|kg|mg|km|cm|mm|ms|Hz|kHz|MHz|GHz|KB|MB|GB|TB)(?:\s|$)"
)
_UNKNOWN_NUM_UNIT = re.compile(
    r"^(?:[A-Za-z]{2,5}\s+[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?|"
    r"[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?\s*[A-Za-z][A-Za-z0-9/^_-]{0,11})$"
)
_CURRENCY_SYMBOLS = {
    "$": "USD", "USD": "USD",
    "\u00a3": "GBP", "GBP": "GBP",
    "\u20ac": "EUR", "EUR": "EUR",
    "\u00a5": "JPY", "JPY": "JPY",
    "CAD": "CAD", "AUD": "AUD",
}
_QUANTITY_VAL = re.compile(
    r"^([$\u00a3\u20ac\u00a5]|(?:USD|EUR|GBP|CAD|AUD|JPY)\s+)?"
    r"([0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?)"
    r"(?:\s*(%|USD|EUR|GBP|CAD|AUD|JPY|MW|mW|kW|GW|kg|g|mg|km|m|cm|mm|ms|s|Hz|kHz|MHz|GHz|KB|MB|GB|TB))?$"
)
_SCALE_OR_UNIT_QUALIFIER = re.compile(
    r"\b(?:per\s+\d+\s+units?|in\s+(?:cents|pence|(?:[a-z]{3}\s+)?(?:thousands|millions|billions))|"
    r"(?:usd|eur|gbp|cad|aud)\s+(?:thousands|millions|billions)|"
    r"(?:case|pack|box|lot|bundle)\s+of\s+\d+|"
    r"x\s*\d+\s*multiplier|scale\s*factor)\b",
    re.I,
)
_STALE_NOTICE = re.compile(
    r"\b(?:obsolete|superseded|discontinued|deprecated|"
    r"archived\s+(?:table|data|version|prices?)|"
    r"historical\s+(?:only|archive|prices?|data)|no\s+longer\s+(?:valid|current|accurate)|"
    r"replaced\s+by|withdrawn|correction\s+notice|errata\b)",
    re.I,
)
_LOOKALIKE = str.maketrans({"0": "o", "1": "l", "i": "l", " ": "", "-": ""})
_INVISIBLE_CHARS = frozenset("\u115f\u1160\u2800\u3164\uffa0\u200b\u200c\u200d\ufeff\u00ad")

_QUOTED_ATOM = r'"([^"\x00-\x1f\x7f]{1,120})"'
_UNQUOTED_ATOM = r'([A-Za-z0-9][A-Za-z0-9 _.-]{0,118}[A-Za-z0-9]|[A-Za-z0-9])'
_SLOT = rf"(?:{_QUOTED_ATOM}|{_UNQUOTED_ATOM})"
_STRICT_EXPLICIT_RE = re.compile(
    rf"^\s*(?:on|from)\s+(https?://[^\s,]+)\s*,\s+"
    rf"(?:what\s+is\s+the|return\s+the|find\s+the)\s+{_SLOT}\s+"
    rf"(?:for|where)\s+{_SLOT}\s*(?:=|is)\s*{_SLOT}\s*[.?]?\s*$",
    re.I,
)


@dataclass(frozen=True)
class TableBinding:
    url: str
    structure: Literal["html_table"]
    headers: tuple[str, ...]
    key_column: int
    field_column: int
    row_index: int
    key_label: str
    key_value: str
    field_label: str
    answer: str
    route_volatility: str
    reusable: bool
    ax_verified: bool
    visibility_verified: bool
    stability_verified: bool
    captured_at: float


@dataclass(frozen=True)
class RankedBinding:
    url: str
    structure: Literal["ranked_list"]
    series_kind: Literal["ol_list", "ranked_rows"]
    series_length: int
    observed_ordinal: str
    item_index: int
    answer: str
    route_volatility: str
    reusable: Literal[False]
    ax_verified: bool
    visibility_verified: bool
    stability_verified: bool
    captured_at: float


VerifiedBinding = TableBinding | RankedBinding


@dataclass(frozen=True)
class LookupTrace:
    url: str
    final_url: str
    http_status: int | None
    document_bytes: int
    route_volatility: str
    resource_policy: str
    stylesheets_requested: int
    stylesheets_loaded: int
    stylesheets_failed: int
    candidate_tables: int
    matching_tables: int
    elapsed_ms: float
    error_category: str | None
    rejection_reason: str | None


@dataclass(frozen=True)
class NativeLookupResult:
    status: Literal["answer", "abstained"]
    answer: str | None
    binding: VerifiedBinding | None
    reason: str | None
    trace: LookupTrace


def is_personalized_page(page_text: str) -> bool:
    """Check rendered page text for full volatility live-page personalization/session markers (zero weakening)."""
    normalized = " ".join((page_text or "").split())
    return bool(_HIGH_PAGE.search(normalized) or _FOR_YOU.search(normalized))


def _unquoted_slot_valid(text: str) -> bool:
    words = re.findall(r"[A-Za-z]+", text.casefold())
    return bool(text.strip()) and not any(w in _UNSUPPORTED_WORDS for w in words)


def parse_strict_lookup_query(goal: str) -> TableQuery | None:
    """Parse an anchored explicit single-lookup query strictly; never weaken unquoted slot rules."""
    if not isinstance(goal, str) or not 1 <= len(goal) <= 512 or external_commit_intent(goal):
        return None
    parsed = parse_table_query(goal)
    if parsed is not None:
        if parsed.key is None or parsed.key.casefold() == parsed.field.casefold():
            return None
        return parsed
    if '"' not in goal:
        return None
    match = _STRICT_EXPLICIT_RE.fullmatch(goal)
    if not match:
        return None
    url = match.group(1)
    if len(url) > 300 or _blocked_url(url):
        return None
    # Preserve exact strict validation on EVERY unquoted slot!
    slots: list[str] = []
    for q_idx, u_idx in ((2, 3), (4, 5), (6, 7)):
        quoted, unquoted = match.group(q_idx), match.group(u_idx)
        if quoted is not None:
            val = quoted.strip()
            if not val:
                return None
            slots.append(val)
        else:
            val = squash(unquoted or "")
            if not _unquoted_slot_valid(val):
                return None
            slots.append(val)
    field, key, value = slots
    if key.casefold() == field.casefold():
        return None
    return TableQuery(url=url, field=field, key=key, value=value)


def _collision_key(value: str) -> str:
    folded = re.sub(r"(?<![0-9])0+(?=[0-9])", "", value.casefold())
    return folded.translate(_LOOKALIKE).replace("rn", "m")


def _clean_literal(text: str) -> str | None:
    if not isinstance(text, str):
        return None
    value = squash(text)
    if not value or len(value) > _MAX_CELL_CHARS or not value.isprintable():
        return None
    if unescape(value) != value:
        return None
    if any(unicodedata.category(ch).startswith("M") or ch in _INVISIBLE_CHARS for ch in value):
        return None
    return value


def _canonical_unit(prefix: str | None, suffix: str | None) -> tuple[str, str] | None:
    """Return (dimension, canonical_unit) or None for a bare unitless number."""
    p = (prefix or "").strip()
    s = (suffix or "").strip()
    if p and s:
        return ("conflict", f"{p}+{s}")
    tok = p or s
    if not tok:
        return None
    if tok in _CURRENCY_SYMBOLS:
        return ("currency", _CURRENCY_SYMBOLS[tok])
    return ("unit", tok)


def _check_quantity_and_context(
    headers: tuple[str, ...],
    rows: list[tuple[str, ...]],
    field_col: int,
    target_row_idx: int,
    context_snippets: list[str],
) -> str | None:
    """Classify the ENTIRE field column independent of target row, plus full contextual notices."""
    field_header = headers[field_col]
    answer = rows[target_row_idx][field_col]
    if _placeholder_line(answer):
        return "placeholder_answer"

    joined_context = "\n".join(s for s in context_snippets if s)
    if _STALE_NOTICE.search(joined_context):
        return "stale_or_superseded_context"

    # Scan EVERY cell in the table for stale notices or scale/pack legends
    for row in rows:
        for cell_txt in row:
            if _STALE_NOTICE.search(cell_txt):
                return "stale_or_superseded_context"
            if _SCALE_OR_UNIT_QUALIFIER.search(cell_txt):
                return "quantity_or_context_qualifier"

    # Parse header denomination / unit dimension (independent of which row is queried!)
    is_money_header = bool(_MONEY_HEADER.search(field_header))
    is_measure_header = bool(_MEASURE_HEADER.search(field_header))
    hdr_unit_match = _HEADER_UNIT_PAREN.search(field_header) or _HEADER_UNIT_BARE.search(field_header)
    hdr_unit = _canonical_unit(None, hdr_unit_match[1]) if hdr_unit_match else None

    header_blob = " ".join(headers)
    has_scale_context = bool(
        _SCALE_OR_UNIT_QUALIFIER.search(joined_context) or _SCALE_OR_UNIT_QUALIFIER.search(header_blob)
    )

    # Classify the ENTIRE column before validating the target row!
    non_empty_vals = [row[field_col] for row in rows if row[field_col] and not _placeholder_line(row[field_col])]
    parsed_vals = [_QUANTITY_VAL.fullmatch(v) for v in non_empty_vals]
    any_unit_bearing = any(m and (m[1] or m[3]) for m in parsed_vals)
    any_unknown_unit = any(m is None and _UNKNOWN_NUM_UNIT.fullmatch(v) for m, v in zip(parsed_vals, non_empty_vals, strict=True))
    all_numeric = bool(non_empty_vals) and all(m is not None for m in parsed_vals)

    # Reject unsupported unit-bearing cells in quantity/measure/money columns instead of treating as literals!
    if any_unknown_unit and (is_money_header or is_measure_header or hdr_unit is not None or any_unit_bearing):
        return "unresolved_quantity_unit"

    is_quantity_column = is_money_header or (hdr_unit is not None) or any_unit_bearing
    if not is_quantity_column:
        # Pure reference-literal column (even if numeric codes like HTTP 200/404):
        # still reject scale qualifiers if column is numeric and scale legend appears.
        if all_numeric and has_scale_context:
            return "quantity_or_context_qualifier"
        return None

    # Quantity column: NEVER allow unresolved scale qualifiers in caption/notes/headers
    if has_scale_context:
        return "quantity_or_context_qualifier"

    # Every non-placeholder cell in a quantity column must parse as a valid quantity
    if not all_numeric:
        return "heterogeneous_quantity_column"

    cell_units = [_canonical_unit(m[1], m[3]) for m in parsed_vals if m is not None]
    if any(u is not None and u[0] == "conflict" for u in cell_units):
        return "heterogeneous_quantity_column"

    # Check compatibility between header unit/money semantics and EVERY cell in the column
    if is_money_header:
        # Money header MUST have currency (never mass/length like "12 kg"!)
        if hdr_unit is not None:
            if hdr_unit[0] != "currency":
                return "heterogeneous_quantity_column"
            # With explicit currency in header (e.g., "Price (USD)"), every cell must either
            # be bare or match that exact currency (NEVER "EUR 12" under "Price (USD)"!).
            for cu in cell_units:
                if cu is not None and cu != hdr_unit:
                    return "heterogeneous_quantity_column"
        else:
            # Bare "Price" header without currency: every cell must carry an identical currency!
            if any(cu is None or cu[0] != "currency" for cu in cell_units):
                return "missing_currency_or_unit"
            if len(set(cell_units)) != 1:
                return "heterogeneous_quantity_column"
    elif hdr_unit is not None:
        # Non-money header with explicit unit (e.g. "Mass (kg)"):
        # every cell must be either all bare (inheriting header unit) OR all matching that exact unit.
        # NEVER mix bare "12" with "200 g" regardless of which row is requested!
        for cu in cell_units:
            if cu is not None and cu != hdr_unit:
                return "heterogeneous_quantity_column"
        if len(set(cell_units)) > 1:
            return "heterogeneous_quantity_column"
    else:
        # No header unit, but at least one cell carries a unit/currency -> ALL cells must match identically!
        if any(cu is None for cu in cell_units) or len(set(cell_units)) != 1:
            return "heterogeneous_quantity_column"

    return None


# Shared JS helper for rigorous rendered-element visibility, cumulative opacity,
# WCAG luminance contrast, transform/blend/writing-mode/direction checks,
# overflow clipping, pseudo-element content, and 3-point + pointer-events:none occlusion.
_VISIBILITY_LIB_JS = r"""
const squash = s => String(s || '').replace(/\s+/g, ' ').trim();

const parseRGBA = str => {
    const m = String(str || '').match(/rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)(?:\s*[,/]\s*([\d.]+))?\s*\)/);
    if (!m) return [0, 0, 0, 0];
    return [parseFloat(m[1]), parseFloat(m[2]), parseFloat(m[3]), m[4] === undefined ? 1 : parseFloat(m[4])];
};

const relLum = ([r, g, b]) => {
    const lin = v => {
        const c = v / 255;
        return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
    };
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
};

const contrastRatio = (rgb1, rgb2) => {
    const l1 = relLum(rgb1), l2 = relLum(rgb2);
    return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
};

const effectiveBg = el => {
    const chain = [];
    let cur = el;
    while (cur && cur.nodeType === 1) {
        chain.push(cur);
        cur = cur.parentElement;
    }
    chain.reverse();
    let [r, g, b] = [255, 255, 255];
    for (const node of chain) {
        const [nr, ng, nb, na] = parseRGBA(getComputedStyle(node).backgroundColor);
        if (na > 0) {
            r = nr * na + r * (1 - na);
            g = ng * na + g * (1 - na);
            b = nb * na + b * (1 - na);
        }
    }
    return [r, g, b];
};

const hasPseudoText = el => {
    for (const pseudo of ['::before', '::after']) {
        const c = getComputedStyle(el, pseudo).content;
        if (c && c !== 'none' && c !== 'normal' && c !== '""' && c !== "''") {
            const unq = c.replace(/^["']|["']$/g, '').trim();
            if (unq.length > 0) return true;
        }
    }
    return false;
};

const collectOverlays = scopeEl => [...document.querySelectorAll('*')].filter(el => {
    if (scopeEl && (scopeEl.contains(el) || el.contains(scopeEl))) return false;
    const st = getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity) < 0.15) return false;
    const isPos = st.position === 'fixed' || st.position === 'sticky' || st.position === 'absolute';
    const isNoPtr = st.pointerEvents === 'none';
    if (!isPos && !isNoPtr) return false;
    const [, , , bgA] = parseRGBA(st.backgroundColor);
    const hasBackdrop = st.backdropFilter && st.backdropFilter !== 'none';
    const hasBgImg = st.backgroundImage && st.backgroundImage !== 'none';
    if (bgA < 0.15 && !hasBackdrop && !hasBgImg) return false;
    const box = el.getBoundingClientRect();
    return box.width >= 2 && box.height >= 2;
});

const isPaintedAbove = (overlay, target) => {
    const ost = getComputedStyle(overlay);
    const tst = getComputedStyle(target);
    const oz = parseInt(ost.zIndex, 10);
    const tz = parseInt(tst.zIndex, 10);
    if (!Number.isNaN(oz) && !Number.isNaN(tz)) return oz >= tz;
    if (!Number.isNaN(oz) && oz > 0) return true;
    if (!Number.isNaN(oz) && oz < 0) return false;
    if (ost.position === 'fixed' && tst.position === 'static') return true;
    const pos = target.compareDocumentPosition(overlay);
    return Boolean(pos & Node.DOCUMENT_POSITION_FOLLOWING);
};

const FORBIDDEN_DESC = 'del, s, strike, input, textarea, select, button, svg, math, iframe, object, embed, video, audio, canvas, template, table';

const verifyRenderedElement = (el, overlays, {forbidDesc = true, allowEmptyText = false} = {}) => {
    if (forbidDesc && el.querySelector(FORBIDDEN_DESC)) {
        return {ok: false, reason: 'pseudo_content_or_formatting'};
    }
    for (const desc of el.querySelectorAll('*')) {
        if (desc.matches('[hidden],[inert],[aria-hidden=true]') ||
            !desc.checkVisibility({opacityProperty: true, visibilityProperty: true})) {
            if (squash(desc.textContent)) return {ok: false, reason: 'hidden_or_occluded'};
        }
        if (hasPseudoText(desc)) return {ok: false, reason: 'pseudo_content_or_formatting'};
    }
    if (hasPseudoText(el)) return {ok: false, reason: 'pseudo_content_or_formatting'};

    el.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'});

    // Walk full ancestor chain with CUMULATIVE opacity and unsupported CSS checks
    let cur = el;
    let cumOpacity = 1.0;
    while (cur && cur.nodeType === 1) {
        if (cur.hasAttribute('hidden') || cur.hasAttribute('inert') ||
            (cur.getAttribute('aria-hidden') || '').toLowerCase() === 'true') {
            return {ok: false, reason: 'hidden_or_occluded'};
        }
        if ((cur.tagName === 'DETAILS' || cur.tagName === 'DIALOG') && !cur.hasAttribute('open')) {
            return {ok: false, reason: 'hidden_or_occluded'};
        }
        const st = getComputedStyle(cur);
        cumOpacity *= parseFloat(st.opacity);
        if (st.display === 'none' || st.visibility === 'hidden' || st.visibility === 'collapse' ||
            cumOpacity < 0.25 || st.contentVisibility === 'hidden') {
            return {ok: false, reason: 'hidden_or_occluded'};
        }
        if (st.textDecorationLine && st.textDecorationLine.includes('line-through')) {
            return {ok: false, reason: 'pseudo_content_or_formatting'};
        }
        if ((st.clipPath && st.clipPath !== 'none') || (st.filter && st.filter !== 'none') ||
            (st.maskImage && st.maskImage !== 'none') || (st.webkitMaskImage && st.webkitMaskImage !== 'none') ||
            (st.transform && st.transform !== 'none') || (st.mixBlendMode && st.mixBlendMode !== 'normal') ||
            (st.writingMode && st.writingMode !== 'horizontal-tb') || (st.direction && st.direction !== 'ltr')) {
            return {ok: false, reason: 'hidden_or_occluded'};
        }
        cur = cur.parentElement;
    }

    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    let textNodes = 0;
    while (walker.nextNode()) {
        const tnode = walker.currentNode;
        if (!tnode.data.trim()) continue;
        textNodes++;
        const parent = tnode.parentElement;
        const st = getComputedStyle(parent);
        if (!parent.checkVisibility({opacityProperty: true, visibilityProperty: true, contentVisibilityAuto: true})) {
            return {ok: false, reason: 'hidden_or_occluded'};
        }
        if (parseFloat(st.fontSize) < 6) return {ok: false, reason: 'hidden_or_occluded'};
        if (st.textDecorationLine && st.textDecorationLine.includes('line-through')) {
            return {ok: false, reason: 'pseudo_content_or_formatting'};
        }
        const [tr, tg, tb, ta] = parseRGBA(st.color);
        const effA = ta * cumOpacity;
        const bg = effectiveBg(parent);
        // Composite text color over effective background with cumulative alpha, then check WCAG luminance contrast
        const compText = [
            tr * effA + bg[0] * (1 - effA),
            tg * effA + bg[1] * (1 - effA),
            tb * effA + bg[2] * (1 - effA),
        ];
        if (effA < 0.25 || contrastRatio(compText, bg) < 2.0) {
            return {ok: false, reason: 'hidden_or_occluded'};
        }
        const range = document.createRange();
        range.selectNodeContents(tnode);
        const rects = [...range.getClientRects()].filter(r => r.width > 0 && r.height > 0);
        if (!rects.length) return {ok: false, reason: 'hidden_or_occluded'};
        for (const r of rects) {
            if (r.width < 1 || r.height < 1 || r.left < -1 || r.top < -1 ||
                r.right > window.innerWidth + 1 || r.bottom > window.innerHeight + 1) {
                return {ok: false, reason: 'hidden_or_occluded'};
            }
            let anc = parent;
            while (anc && anc.nodeType === 1 && anc !== document.documentElement) {
                const ast = getComputedStyle(anc);
                if (['hidden', 'clip', 'scroll', 'auto'].includes(ast.overflowX) ||
                    ['hidden', 'clip', 'scroll', 'auto'].includes(ast.overflowY)) {
                    const ab = anc.getBoundingClientRect();
                    if (r.left < ab.left - 2 || r.right > ab.right + 2 ||
                        r.top < ab.top - 2 || r.bottom > ab.bottom + 2) {
                        return {ok: false, reason: 'hidden_or_occluded'};
                    }
                }
                anc = anc.parentElement;
            }
            const cy = r.top + r.height / 2;
            for (const frac of [0.2, 0.5, 0.8]) {
                const cx = r.left + r.width * frac;
                const hit = document.elementFromPoint(cx, cy);
                if (!hit || !el.contains(hit)) {
                    return {ok: false, reason: 'hidden_or_occluded'};
                }
                for (const ov of overlays) {
                    const ob = ov.getBoundingClientRect();
                    if (cx >= ob.left && cx <= ob.right && cy >= ob.top && cy <= ob.bottom && isPaintedAbove(ov, el)) {
                        return {ok: false, reason: 'hidden_or_occluded'};
                    }
                }
            }
        }
    }
    if (textNodes === 0 && !allowEmptyText) return {ok: false, reason: 'hidden_or_occluded'};
    return {ok: true, rect: el.getBoundingClientRect().toJSON(), text: squash(el.innerText)};
};
"""


# Stage 3: Broad competitor discovery BEFORE strict eligibility filtering!
_DISCOVER_TABLE_JS = r"""([keyLabel, fieldLabel, keyValue]) => {
    const squash = s => String(s || '').replace(/\s+/g, ' ').trim();
    if (!document.body || document.readyState !== 'complete') {
        return {ok: false, reason: 'document_not_ready', candidate_tables: 0, matching_tables: 0};
    }
    if (document.querySelector('meta[http-equiv=refresh i], [aria-busy=true]')) {
        return {ok: false, reason: 'page_refresh_or_busy', candidate_tables: 0, matching_tables: 0};
    }
    const openModal = [...document.querySelectorAll('dialog[open], [aria-modal=true], [role=dialog]')].some(el => {
        const b = el.getBoundingClientRect();
        return b.width > 0 && b.height > 0 && el.checkVisibility({opacityProperty: true, visibilityProperty: true});
    });
    if (openModal) {
        return {ok: false, reason: 'hidden_or_occluded', candidate_tables: 0, matching_tables: 0};
    }

    const allTables = [...document.querySelectorAll('table')];
    const matching = [];
    const competingInvalid = [];
    const wantKeyLow = keyLabel.toLowerCase();
    const wantFieldLow = fieldLabel.toLowerCase();

    for (let tIdx = 0; tIdx < allTables.length; tIdx++) {
        const table = allTables[tIdx];
        const directRows = [...table.querySelectorAll('tr')].filter(r => r.closest('table') === table);
        if (directRows.length < 2) continue;

        // BROAD COMPETITOR DETECTION FIRST: inspect thead rows AND first 2 direct rows
        // (both <th> and <td>!) so a table with <td> headers or grouped leading header
        // rows NEVER silently disappears from ambiguity checks!
        const headerBand = [];
        for (const r of table.querySelectorAll(':scope > thead > tr')) headerBand.push(r);
        for (const r of directRows.slice(0, 2)) {
            if (!headerBand.includes(r)) headerBand.push(r);
        }
        const isSchemaCompetitor = headerBand.some(r => {
            const texts = [...r.children]
                .filter(c => c.tagName === 'TH' || c.tagName === 'TD')
                .map(c => squash(c.innerText).toLowerCase());
            return texts.includes(wantKeyLow) && texts.includes(wantFieldLow);
        });
        if (!isSchemaCompetitor) continue;

        // Now apply STRICT eligibility checks to this confirmed schema competitor.
        const firstRow = directRows[0];
        const headerCells = [...firstRow.children].filter(c => c.tagName === 'TH' || c.tagName === 'TD');
        const allTh = headerCells.length > 0 && headerCells.every(c => c.tagName === 'TH');
        const headers = headerCells.map(c => squash(c.innerText));
        const lowerHeaders = headers.map(h => h.toLowerCase());
        const exactKeyIdx = headers.indexOf(keyLabel);
        const exactFieldIdx = headers.indexOf(fieldLabel);

        const hasExact = allTh && exactKeyIdx !== -1 && exactFieldIdx !== -1;
        const dupHeaders = new Set(lowerHeaders).size !== lowerHeaders.length;
        const hasNested = !!table.querySelector('table');
        const hasTfoot = !!table.querySelector('tfoot tr');
        const hasComplexHeaderAttr = !!table.querySelector('[headers], th[scope]:not([scope=col i])');
        const multipleThead = table.querySelectorAll(':scope > thead').length > 1;
        const extraTheadRows = [...table.querySelectorAll(':scope > thead > tr')].length > 1;
        const hasShadow = [...table.querySelectorAll('*')].some(el => !!el.shadowRoot);

        let malformed = (!hasExact || dupHeaders || hasNested || hasTfoot || hasShadow ||
                         hasComplexHeaderAttr || multipleThead || extraTheadRows ||
                         headers.length > 64 || directRows.length - 1 > 5000 ||
                         headerCells.some(c => c.colSpan !== 1 || c.rowSpan !== 1));

        const parsedRows = [];
        const hiddenKeyMatches = [];
        const visibleKeyMatches = [];

        if (!malformed) {
            for (let rIdx = 1; rIdx < directRows.length; rIdx++) {
                const row = directRows[rIdx];
                const cells = [...row.children].filter(c => c.tagName === 'TD' || c.tagName === 'TH');
                if (cells.length !== headers.length ||
                    cells.some(c => c.tagName !== 'TD' || c.colSpan !== 1 || c.rowSpan !== 1)) {
                    malformed = true;
                    break;
                }
                const texts = cells.map(c => squash(c.innerText));
                if (texts.every(t => !t)) {
                    malformed = true;
                    break;
                }
                const rowVis = row.checkVisibility({opacityProperty: true, visibilityProperty: true}) &&
                               !row.closest('[hidden],[inert],[aria-hidden=true]') &&
                               getComputedStyle(row).display !== 'none' &&
                               getComputedStyle(row).visibility !== 'hidden' &&
                               parseFloat(getComputedStyle(row).opacity) >= 0.25;
                parsedRows.push({rIdx, texts, rowVis});
                if (texts[exactKeyIdx] === keyValue) {
                    if (rowVis) visibleKeyMatches.push(rIdx - 1);
                    else hiddenKeyMatches.push(rIdx - 1);
                }
            }
        }

        const tableVis = table.checkVisibility({opacityProperty: true, visibilityProperty: true}) &&
                         !table.closest('[hidden],[inert],[aria-hidden=true]') &&
                         getComputedStyle(table).display !== 'none' &&
                         getComputedStyle(table).visibility !== 'hidden';

        if (malformed || !tableVis) {
            competingInvalid.push({tIdx, malformed, tableVis, hasExact});
        } else {
            matching.push({
                tIdx, headers, keyCol: exactKeyIdx, fieldCol: exactFieldIdx,
                rows: parsedRows.map(r => r.texts),
                hiddenRows: parsedRows.filter(r => !r.rowVis).length,
                visibleKeyMatches, hiddenKeyMatches,
            });
        }
    }

    const totalSchema = matching.length + competingInvalid.length;
    if (totalSchema === 0) {
        return {ok: false, reason: 'no_matching_table', candidate_tables: allTables.length, matching_tables: 0};
    }
    if (competingInvalid.length > 0) {
        if (matching.length === 0) {
            return {
                ok: false,
                reason: competingInvalid[0].tableVis ? 'malformed_table_structure' : 'hidden_or_occluded',
                candidate_tables: allTables.length,
                matching_tables: totalSchema,
            };
        }
        return {ok: false, reason: 'ambiguous_competing_table', candidate_tables: allTables.length, matching_tables: totalSchema};
    }
    if (matching.length > 1) {
        return {ok: false, reason: 'ambiguous_competing_table', candidate_tables: allTables.length, matching_tables: totalSchema};
    }

    const winner = matching[0];
    if (winner.hiddenRows > 0) {
        return {ok: false, reason: 'hidden_or_occluded', candidate_tables: allTables.length, matching_tables: 1};
    }
    if (winner.hiddenKeyMatches.length > 0 || winner.visibleKeyMatches.length > 1) {
        return {ok: false, reason: 'ambiguous_duplicate_row', candidate_tables: allTables.length, matching_tables: 1};
    }
    if (winner.visibleKeyMatches.length === 0) {
        return {ok: false, reason: 'no_matching_row', candidate_tables: allTables.length, matching_tables: 1};
    }

    const targetDataIdx = winner.visibleKeyMatches[0];
    const table = allTables[winner.tIdx];

    // Expanded context collection: document title, enclosing section headings, caption,
    // aria-describedby, preceding AND following sibling notes/footnotes, and alert banners!
    const contextSnippets = [];
    if (document.title) contextSnippets.push(squash(document.title));
    const cap = table.querySelector(':scope > caption');
    if (cap) contextSnippets.push(squash(cap.innerText));
    const descId = table.getAttribute('aria-describedby');
    if (descId) {
        for (const id of descId.split(/\s+/)) {
            const el = document.getElementById(id);
            if (el) contextSnippets.push(squash(el.innerText).slice(0, 2000));
        }
    }
    const section = table.closest('section, article, main');
    if (section) {
        for (const h of section.querySelectorAll(':scope > h1, :scope > h2, :scope > h3')) {
            const t = squash(h.innerText);
            if (t) contextSnippets.push(t.slice(0, 600));
        }
    }
    const noteSel = 'h1,h2,h3,h4,h5,h6,p,div.note,div.warning,aside,footer,small,[role=note],[role=alert]';
    let prev = table.previousElementSibling;
    for (let step = 0; step < 3 && prev; step++, prev = prev.previousElementSibling) {
        if (prev.matches(noteSel)) {
            const t = squash(prev.innerText);
            if (t) contextSnippets.push(t.slice(0, 2000));
        }
    }
    let nxt = table.nextElementSibling;
    for (let step = 0; step < 3 && nxt; step++, nxt = nxt.nextElementSibling) {
        if (nxt.matches(noteSel)) {
            const t = squash(nxt.innerText);
            if (t) contextSnippets.push(t.slice(0, 2000));
        }
    }
    for (const banner of document.querySelectorAll('[role=alert], .deprecated, .obsolete, .warning, .admonition.warning')) {
        const b = banner.getBoundingClientRect();
        if (b.width > 0 && b.height > 0 && banner.checkVisibility({opacityProperty: true, visibilityProperty: true})) {
            const t = squash(banner.innerText);
            if (t) contextSnippets.push(t.slice(0, 2000));
        }
    }

    return {
        ok: true,
        candidate_tables: allTables.length,
        matching_tables: 1,
        tableIndex: winner.tIdx,
        headers: winner.headers,
        keyCol: winner.keyCol,
        fieldCol: winner.fieldCol,
        rowIndex: targetDataIdx,
        rows: winner.rows,
        contextSnippets,
    };
}"""


_VERIFY_TABLE_VISIBILITY_JS = (
    "([tableIndex, keyCol, fieldCol, rowIndex]) => {\n"
    + _VISIBILITY_LIB_JS
    + r"""
    const table = document.querySelectorAll('table')[tableIndex];
    if (!table) return {ok: false, reason: 'table_disappeared'};
    const directRows = [...table.querySelectorAll('tr')].filter(r => r.closest('table') === table);
    const headerRow = directRows[0];
    const targetRow = directRows[rowIndex + 1];
    if (!headerRow || !targetRow) return {ok: false, reason: 'row_disappeared'};

    const keyTh = headerRow.children[keyCol];
    const fieldTh = headerRow.children[fieldCol];
    const keyTd = targetRow.children[keyCol];
    const fieldTd = targetRow.children[fieldCol];
    if (!keyTh || !fieldTh || !keyTd || !fieldTd) return {ok: false, reason: 'cell_disappeared'};

    const overlays = collectOverlays(table);
    const rKeyTh = verifyRenderedElement(keyTh, overlays);
    if (!rKeyTh.ok) return rKeyTh;
    const rFieldTh = verifyRenderedElement(fieldTh, overlays);
    if (!rFieldTh.ok) return rFieldTh;
    const headerTop = headerRow.getBoundingClientRect().top + window.scrollY;
    const headerBottom = headerRow.getBoundingClientRect().bottom + window.scrollY;
    const keyThX = [rKeyTh.rect.left + window.scrollX, rKeyTh.rect.right + window.scrollX];
    const fieldThX = [rFieldTh.rect.left + window.scrollX, rFieldTh.rect.right + window.scrollX];

    const rKeyTd = verifyRenderedElement(keyTd, overlays);
    if (!rKeyTd.ok) return rKeyTd;
    const rFieldTd = verifyRenderedElement(fieldTd, overlays);
    if (!rFieldTd.ok) return rFieldTd;
    const rowTop = targetRow.getBoundingClientRect().top + window.scrollY;
    const keyTdX = [rKeyTd.rect.left + window.scrollX, rKeyTd.rect.right + window.scrollX];
    const fieldTdX = [rFieldTd.rect.left + window.scrollX, rFieldTd.rect.right + window.scrollX];

    // Stronger centered column alignment: cell center must lie within header x-span OR header center within cell x-span.
    const aligned = (a, b) => {
        const ca = (a[0] + a[1]) / 2;
        const cb = (b[0] + b[1]) / 2;
        return (cb >= a[0] - 2 && cb <= a[1] + 2) || (ca >= b[0] - 2 && ca <= b[1] + 2);
    };
    if (!aligned(keyThX, keyTdX) || !aligned(fieldThX, fieldTdX) || rowTop < headerBottom - 2 || rowTop < headerTop) {
        return {ok: false, reason: 'visual_order_mismatch'};
    }

    return {
        ok: true,
        keyThText: rKeyTh.text,
        fieldThText: rFieldTh.text,
        keyTdText: rKeyTd.text,
        fieldTdText: rFieldTd.text,
        url: location.href,
    };
}"""
)


# Stage 8: Hardened, completely generic ranked-list discovery + full shared visibility check.
# - Rejects <ol reversed>, non-positive start, and <th>-headed data tables.
# - Tracks competing ranked series of >= 2 items so short competitors never silently vanish.
# - Requires explicit rank punctuation ("1." or "#1") on headerless rows (never bare numeric IDs!).
# - Rejects multi-column non-title data rows (inventory-table anti-cheat).
# - Runs the EXACT SAME shared verifyRenderedElement on BOTH rankEl and titleEl!
_DISCOVER_AND_VERIFY_RANKED_JS = (
    "([rankNum]) => {\n"
    + _VISIBILITY_LIB_JS
    + r"""
    if (!document.body || document.readyState !== 'complete') {
        return {ok: false, reason: 'document_not_ready'};
    }
    if (document.querySelector('meta[http-equiv=refresh i], [aria-busy=true]')) {
        return {ok: false, reason: 'page_refresh_or_busy'};
    }
    const openModal = [...document.querySelectorAll('dialog[open], [aria-modal=true], [role=dialog]')].some(el => {
        const b = el.getBoundingClientRect();
        return b.width > 0 && b.height > 0 && el.checkVisibility({opacityProperty: true, visibilityProperty: true});
    });
    if (openModal) return {ok: false, reason: 'hidden_or_occluded'};

    // Require explicit ordinal syntax ("1." or "#1") in headerless rows so bare sequential IDs don't match.
    const explicitRankOrdinal = txt => {
        const s = squash(txt);
        const m = s.match(/^(?:#([1-9]\d{0,3})|([1-9]\d{0,3})\.)$/);
        return m ? parseInt(m[1] || m[2], 10) : null;
    };

    const isVisBasic = el => {
        if (!el || el.hasAttribute('hidden') || el.hasAttribute('inert') ||
            (el.getAttribute('aria-hidden') || '').toLowerCase() === 'true') return false;
        const st = getComputedStyle(el);
        if (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity) < 0.25) return false;
        const b = el.getBoundingClientRect();
        return b.width >= 1 && b.height >= 1 && el.checkVisibility({opacityProperty: true, visibilityProperty: true});
    };

    const allSeries = [];
    const tables = [...document.querySelectorAll('table')];
    for (let tIdx = 0; tIdx < tables.length; tIdx++) {
        const table = tables[tIdx];
        // Use PHYSICAL direct-row indices so discovery and CDP reconstruction share the EXACT coordinate system!
        const allRows = [...table.querySelectorAll('tr')].filter(r => r.closest('table') === table);
        if (allRows.length < 2) continue;
        // NEVER treat a <th>-headed data table as a headerless ranked list!
        const firstVisRow = allRows.find(r => isVisBasic(r));
        if (!firstVisRow || [...firstVisRow.children].some(c => c.tagName === 'TH')) continue;
        const items = [];
        for (let rIdx = 0; rIdx < allRows.length; rIdx++) {
            const row = allRows[rIdx];
            if (!isVisBasic(row)) continue;
            const cells = [...row.children].filter(c => (c.tagName === 'TD' || c.tagName === 'TH') && isVisBasic(c));
            if (cells.length < 2) continue;
            const ord = explicitRankOrdinal(cells[0].innerText);
            if (ord === null) continue;
            // Reject multi-column inventory/data rows (more than 1 distinct non-empty content cell after rank)
            const contentCells = cells.slice(1).filter(c => squash(c.innerText).length > 0);
            if (contentCells.length !== 1) continue;
            items.push({
                container: row, rankEl: cells[0], ord, observedOrdinal: squash(cells[0].innerText),
                contentCell: contentCells[0], itemIndex: rIdx, tableIndex: tIdx,
            });
        }
        if (items.length >= 2) {
            allSeries.push({kind: 'ranked_rows', rootIndex: tIdx, items});
        }
    }

    const ols = [...document.querySelectorAll('ol')];
    for (let oIdx = 0; oIdx < ols.length; oIdx++) {
        const ol = ols[oIdx];
        if (!isVisBasic(ol)) continue;
        // Use PHYSICAL <li> indices matching CDP reconstruction!
        const allLis = [...ol.children].filter(c => c.tagName === 'LI');
        const visLis = allLis.filter(c => isVisBasic(c));
        if (visLis.length < 2) continue;
        const listStyle = getComputedStyle(ol).listStyleType;
        const isReversed = ol.hasAttribute('reversed');
        const rawStart = ol.getAttribute('start');
        const startNum = rawStart === null ? 1 : (/^-?\d+$/.test(rawStart.trim()) ? parseInt(rawStart.trim(), 10) : NaN);
        const unsupported = isReversed || !Number.isFinite(startNum) || startNum < 1 ||
                            (listStyle !== 'decimal' && listStyle !== 'decimal-leading-zero');
        if (unsupported) {
            allSeries.push({kind: 'ol_list', rootIndex: oIdx, items: [], invalid: true});
            continue;
        }
        const items = [];
        let counter = startNum;
        for (let i = 0; i < allLis.length; i++) {
            const li = allLis[i];
            if (!isVisBasic(li)) continue;
            const valAttr = li.getAttribute('value');
            if (valAttr !== null) {
                if (!/^[1-9]\d*$/.test(valAttr.trim())) {
                    allSeries.push({kind: 'ol_list', rootIndex: oIdx, items: [], invalid: true});
                    items.length = 0;
                    break;
                }
                counter = parseInt(valAttr.trim(), 10);
            }
            items.push({
                container: li, rankEl: li, ord: counter, observedOrdinal: `${counter}.`,
                contentCell: li, itemIndex: i, olIndex: oIdx,
            });
            counter++;
        }
        if (items.length >= 2) {
            allSeries.push({kind: 'ol_list', rootIndex: oIdx, items, invalid: false});
        }
    }

    if (allSeries.length === 0) {
        return {ok: false, reason: 'no_matching_ranked_item'};
    }

    // Evaluate ALL competing series (even >= 2 items!) so short/invalid competitors cannot silently vanish!
    const validMatches = [];
    let invalidCompetitors = 0;
    for (const series of allSeries) {
        if (series.invalid) {
            invalidCompetitors++;
            continue;
        }
        const ords = series.items.map(it => it.ord);
        if (new Set(ords).size !== ords.length) {
            invalidCompetitors++;
            continue;
        }
        let ascending = true;
        for (let i = 1; i < ords.length; i++) {
            if (ords[i] !== ords[i - 1] + 1) { ascending = false; break; }
        }
        if (!ascending) {
            invalidCompetitors++;
            continue;
        }
        const found = series.items.filter(it => it.ord === rankNum);
        if (found.length === 1) {
            validMatches.push({series, item: found[0]});
        }
    }

    if (validMatches.length === 0) {
        return {ok: false, reason: invalidCompetitors ? 'unsupported_ranked_numbering' : 'no_matching_ranked_item'};
    }
    if (validMatches.length > 1 || invalidCompetitors > 0) {
        return {ok: false, reason: 'ambiguous_competing_ranked_list'};
    }

    const {series, item} = validMatches[0];
    // Require a substantial series (>= 5 items) for confident single-series ranking
    if (series.items.length < 5) {
        return {ok: false, reason: 'no_matching_ranked_item'};
    }

    // Verify consistent primary-title structure across the series (not a random column with 1 link)
    const isParenthesized = (link, container) => {
        const prev = link.previousSibling;
        const next = link.nextSibling;
        if (prev && next && prev.nodeType === 3 && next.nodeType === 3 &&
            prev.data.trimEnd().endsWith('(') && next.data.trimStart().startsWith(')')) {
            return true;
        }
        let cur = link.parentElement;
        while (cur && cur !== container) {
            const t = squash(cur.innerText);
            if (/^\(.*\)$/.test(t) && t.includes(squash(link.innerText))) return true;
            cur = cur.parentElement;
        }
        return false;
    };

    const pickTitle = it => {
        const cell = it.contentCell;
        const headings = [...cell.querySelectorAll('h1,h2,h3,h4,h5,h6')].filter(h => isVisBasic(h) && squash(h.innerText));
        if (headings.length === 1) {
            const innerLinks = [...headings[0].querySelectorAll('a[href]')].filter(a => isVisBasic(a) && squash(a.innerText));
            if (innerLinks.length === 1 && squash(innerLinks[0].innerText) === squash(headings[0].innerText)) {
                return {ok: true, el: innerLinks[0], kind: 'heading_link'};
            }
            return {ok: true, el: headings[0], kind: 'heading'};
        }
        if (headings.length > 1) return {ok: false, reason: 'ambiguous_ranked_title'};
        const links = [...cell.querySelectorAll('a[href]')]
            .filter(a => a !== it.rankEl && isVisBasic(a) && squash(a.innerText))
            .map(a => ({el: a, text: squash(a.innerText), fs: parseFloat(getComputedStyle(a).fontSize) || 0, inParens: isParenthesized(a, it.container)}));
        const primary = links.filter(l => !l.inParens);
        if (primary.length === 1) {
            // Ensure cell isn't mostly unrelated plain text (e.g. "Widget A manufactured by <a>Acme</a>")
            const cellWithoutParens = squash(cell.innerText).replace(/\([^)]*\)/g, '').trim();
            const linkTxt = primary[0].text;
            if (cellWithoutParens !== linkTxt) {
                return {ok: false, reason: 'ambiguous_ranked_title'};
            }
            return {ok: true, el: primary[0].el, kind: 'link'};
        }
        if (primary.length > 1) {
            const maxFs = Math.max(...primary.map(l => l.fs));
            const largest = primary.filter(l => l.fs >= maxFs - 0.5);
            if (largest.length === 1) {
                const cellWithoutParens = squash(cell.innerText).replace(/\([^)]*\)/g, '').trim();
                if (cellWithoutParens !== largest[0].text) {
                    return {ok: false, reason: 'ambiguous_ranked_title'};
                }
                return {ok: true, el: largest[0].el, kind: 'link'};
            }
            return {ok: false, reason: 'ambiguous_ranked_title'};
        }
        return {ok: false, reason: 'no_matching_ranked_item'};
    };

    const chosen = pickTitle(item);
    if (!chosen.ok) return chosen;

    // Verify consistency across the first 5 items of the series (must share the same primary title pattern)
    let consistentCount = 0;
    for (const peer of series.items.slice(0, 5)) {
        const p = pickTitle(peer);
        if (p.ok && p.kind === chosen.kind) consistentCount++;
    }
    if (consistentCount < 5) {
        return {ok: false, reason: 'ambiguous_ranked_title'};
    }

    const titleEl = chosen.el;
    const scopeRoot = series.kind === 'ol_list'
        ? document.querySelectorAll('ol')[series.rootIndex]
        : document.querySelectorAll('table')[series.rootIndex];
    const overlays = collectOverlays(scopeRoot);

    // Run the EXACT SAME strict shared rendered-visibility check on BOTH rankEl and titleEl!
    const visTitle = verifyRenderedElement(titleEl, overlays, {forbidDesc: true});
    if (!visTitle.ok) return visTitle;
    if (series.kind === 'ranked_rows') {
        const visRank = verifyRenderedElement(item.rankEl, overlays, {forbidDesc: true});
        if (!visRank.ok) return visRank;
    }

    // Return deterministic structural locator indices (NO window globals for page JS to tamper with!)
    const allLinksInCell = [...item.contentCell.querySelectorAll('a[href], h1, h2, h3, h4, h5, h6')];
    const titleSelectorIdx = allLinksInCell.indexOf(titleEl);
    if (titleSelectorIdx < 0) return {ok: false, reason: 'ambiguous_ranked_title'};

    return {
        ok: true,
        seriesKind: series.kind,
        seriesLength: series.items.length,
        rootIndex: series.rootIndex,
        itemIndex: item.itemIndex,
        titleSelectorIdx,
        observedOrdinal: item.observedOrdinal,
        titleText: visTitle.text,
        url: location.href,
    };
}"""
)


def _verify_cdp_ax_table(tab, t_idx: int, row_idx: int, key_col: int, field_col: int,
                         key_th_txt: str, field_th_txt: str, key_td_txt: str, field_td_txt: str) -> bool:
    """Bind exact live table DOM elements to Chromium's AX tree via backendDOMNodeId."""
    node_expr = (
        f"(() => {{ const t = document.querySelectorAll('table')[{t_idx}]; "
        f"const rs = [...t.querySelectorAll('tr')].filter(r => r.closest('table') === t); "
        f"const hr = rs[0], tr = rs[{row_idx + 1}]; "
        f"return [t, tr, hr.children[{key_col}], hr.children[{field_col}], "
        f"tr.children[{key_col}], tr.children[{field_col}]]; }})()"
    )
    specs = [
        ({"table"}, None),
        ({"row"}, None),
        ({"columnheader"}, key_th_txt),
        ({"columnheader"}, field_th_txt),
        ({"cell"}, key_td_txt),
        ({"cell"}, field_td_txt),
    ]
    return _verify_cdp_ax_common(tab, node_expr, specs, verify_table_ownership=True)


def _verify_cdp_ax_ranked(tab, series_kind: str, root_idx: int, item_idx: int,
                          title_sel_idx: int, observed_ordinal: str, clean_title: str) -> tuple[bool, tuple[int, ...]]:
    """Bind COMPLETE ranked-list ownership (series/item/ordinal/title) via CDP backendDOMNodeId."""
    cdp = tab.context.new_cdp_session(tab)
    obj_id = None
    try:
        cdp.send("DOM.getDocument", {"depth": 0})
        if series_kind == "ol_list":
            expr = (
                f"(() => {{ const ol = document.querySelectorAll('ol')[{root_idx}]; "
                f"const lis = [...ol.children].filter(c => c.tagName === 'LI'); "
                f"const li = lis[{item_idx}]; "
                f"const els = [...li.querySelectorAll('a[href], h1, h2, h3, h4, h5, h6')]; "
                f"return [ol, li, els[{title_sel_idx}]]; }})()"
            )
        else:
            expr = (
                f"(() => {{ const t = document.querySelectorAll('table')[{root_idx}]; "
                f"const rs = [...t.querySelectorAll('tr')].filter(r => r.closest('table') === t); "
                f"const row = rs[{item_idx}]; "
                f"const cells = [...row.children].filter(c => (c.tagName === 'TD' || c.tagName === 'TH') && "
                f"c.checkVisibility({{opacityProperty:true,visibilityProperty:true}})); "
                f"const content = cells.slice(1).filter(c => c.innerText.trim().length > 0)[0]; "
                f"const els = [...content.querySelectorAll('a[href], h1, h2, h3, h4, h5, h6')]; "
                f"return [row, cells[0], els[{title_sel_idx}]]; }})()"
            )
        eval_res = cdp.send("Runtime.evaluate", {"expression": expr, "returnByValue": False})
        if "exceptionDetails" in eval_res:
            return False, ()
        obj_id = eval_res.get("result", {}).get("objectId")
        if not obj_id:
            return False, ()
        props = cdp.send("Runtime.getProperties", {"objectId": obj_id, "ownProperties": True})["result"]
        by_idx = {int(p["name"]): p["value"]["objectId"] for p in props if p["name"].isdigit() and p.get("value", {}).get("objectId")}
        if len(by_idx) != 3:
            return False, ()
        bids = tuple(cdp.send("DOM.describeNode", {"objectId": by_idx[i]})["node"]["backendNodeId"] for i in range(3))

        ax_nodes = cdp.send("Accessibility.getFullAXTree")["nodes"]
        by_ax_id = {n["nodeId"]: n for n in ax_nodes}
        by_backend_all: dict[int, list[dict]] = {}
        for n in ax_nodes:
            b = n.get("backendDOMNodeId")
            if b is not None:
                by_backend_all.setdefault(b, []).append(n)

        def active_node(bid: int) -> dict | None:
            for n in by_backend_all.get(bid, ()):
                if not n.get("ignored"):
                    return n
            return None

        def is_desc(nid: str, anc_id: str) -> bool:
            cur = by_ax_id.get(nid)
            for _ in range(16):
                if not cur:
                    return False
                pid = cur.get("parentId")
                if pid == anc_id:
                    return True
                cur = by_ax_id.get(pid) if pid else None
            return False

        title_ax = active_node(bids[2])
        if not title_ax or title_ax.get("role", {}).get("value") not in {"link", "heading"}:
            return False, ()
        if not _ax_text_clean_and_exact(title_ax, by_ax_id, clean_title):
            return False, ()

        if series_kind == "ol_list":
            ol_ax = active_node(bids[0])
            li_ax = active_node(bids[1])
            if not ol_ax or not li_ax:
                return False, ()
            if ol_ax.get("role", {}).get("value") != "list" or li_ax.get("role", {}).get("value") != "listitem":
                return False, ()
            if not is_desc(li_ax["nodeId"], ol_ax["nodeId"]) or not is_desc(title_ax["nodeId"], li_ax["nodeId"]):
                return False, ()
            # Independently verify Chromium's rendered AX ListMarker inside THIS EXACT <li>!
            markers = []
            stack = list(li_ax.get("childIds", []))
            while stack:
                cid = stack.pop()
                child = by_ax_id.get(cid)
                if not child or child.get("ignored"):
                    continue
                if child.get("role", {}).get("value") == "ListMarker":
                    markers.append(squash(child.get("name", {}).get("value", "")))
                elif child.get("role", {}).get("value") not in {"list", "listitem"}:
                    stack.extend(child.get("childIds", []))
            if markers != [observed_ordinal]:
                return False, ()
            return True, bids

        # For ranked_rows: collect ALL unignored StaticText descendants of the rank cell and require
        # their joined visible AX text to equal observed_ordinal cleanly (no extra hidden/aria overrides!).
        rank_nodes = by_backend_all.get(bids[1], ())
        static_texts: list[str] = []
        stack = [n["nodeId"] for n in rank_nodes]
        seen = set()
        while stack:
            nid = stack.pop(0)
            if nid in seen:
                continue
            seen.add(nid)
            node = by_ax_id.get(nid)
            if not node:
                continue
            if not node.get("ignored"):
                if node.get("description", {}).get("value"):
                    return False, ()
                for src in node.get("name", {}).get("sources", []):
                    if src.get("type") != "contents" and "value" in src and not src.get("superseded"):
                        return False, ()
                if node.get("role", {}).get("value") == "StaticText":
                    txt = squash(node.get("name", {}).get("value", ""))
                    if txt:
                        static_texts.append(txt)
            stack.extend(node.get("childIds", []))
        if squash(" ".join(static_texts)) != observed_ordinal:
            return False, ()
        row_ax = active_node(bids[0])
        if row_ax is not None and not is_desc(title_ax["nodeId"], row_ax["nodeId"]):
            return False, ()
        return True, bids
    except Exception:
        return False, ()
    finally:
        if obj_id:
            try:
                cdp.send("Runtime.releaseObject", {"objectId": obj_id})
            except Exception:
                pass
        try:
            cdp.detach()
        except Exception:
            pass


def _ax_text_clean_and_exact(ax: dict, by_ax_id: dict[str, dict], expected_text: str) -> bool:
    if ax.get("description", {}).get("value"):
        return False
    if any(p.get("name") == "roledescription" for p in ax.get("properties", [])):
        return False
    name_obj = ax.get("name", {})
    for src in name_obj.get("sources", []):
        if src.get("type") != "contents" and "value" in src and not src.get("superseded"):
            return False
    if squash(name_obj.get("value", "")) != expected_text:
        return False
    stack = list(ax.get("childIds", []))
    while stack:
        cid = stack.pop()
        child = by_ax_id.get(cid)
        if not child or child.get("ignored"):
            continue
        if child.get("description", {}).get("value"):
            return False
        for src in child.get("name", {}).get("sources", []):
            if src.get("type") != "contents" and "value" in src and not src.get("superseded"):
                return False
        stack.extend(child.get("childIds", []))
    return True


def _verify_cdp_ax_common(tab, js_node_array_expr: str,
                          expected_specs: list[tuple[set[str], str | None]],
                          *, verify_table_ownership: bool) -> tuple[bool, tuple[int, ...]]:
    cdp = tab.context.new_cdp_session(tab)
    obj_id = None
    try:
        cdp.send("DOM.getDocument", {"depth": 0})
        eval_res = cdp.send("Runtime.evaluate", {"expression": js_node_array_expr, "returnByValue": False})
        if "exceptionDetails" in eval_res:
            return False, ()
        obj_id = eval_res.get("result", {}).get("objectId")
        if not obj_id:
            return False, ()
        props = cdp.send("Runtime.getProperties", {"objectId": obj_id, "ownProperties": True})["result"]
        by_index = {
            int(p["name"]): p["value"]["objectId"]
            for p in props
            if p["name"].isdigit() and p.get("value", {}).get("objectId")
        }
        if len(by_index) != len(expected_specs):
            return False, ()
        backend_ids = tuple(
            cdp.send("DOM.describeNode", {"objectId": by_index[idx]})["node"]["backendNodeId"]
            for idx in range(len(expected_specs))
        )
        ax_nodes = cdp.send("Accessibility.getFullAXTree")["nodes"]
        by_backend: dict[int, dict] = {}
        by_ax_id: dict[str, dict] = {}
        for node in ax_nodes:
            by_ax_id[node["nodeId"]] = node
            bid = node.get("backendDOMNodeId")
            if bid is not None and not node.get("ignored"):
                by_backend[bid] = node

        matched_ax: list[dict] = []
        for bid, (allowed_roles, expected_text) in zip(backend_ids, expected_specs, strict=True):
            ax = by_backend.get(bid)
            if not ax or ax.get("ignored"):
                return False, ()
            if ax.get("role", {}).get("value", "") not in allowed_roles:
                return False, ()
            if ax.get("description", {}).get("value"):
                return False, ()
            if any(p.get("name") == "roledescription" for p in ax.get("properties", [])):
                return False, ()
            if expected_text is not None and not _ax_text_clean_and_exact(ax, by_ax_id, expected_text):
                return False, ()
            matched_ax.append(ax)

        if verify_table_ownership and len(matched_ax) == 6:
            table_id = matched_ax[0]["nodeId"]
            row_id = matched_ax[1]["nodeId"]

            def is_desc(nid: str, anc_id: str) -> bool:
                cur = by_ax_id.get(nid)
                for _ in range(12):
                    if not cur:
                        return False
                    pid = cur.get("parentId")
                    if pid == anc_id:
                        return True
                    cur = by_ax_id.get(pid) if pid else None
                return False

            if not is_desc(row_id, table_id):
                return False, ()
            if not all(is_desc(h["nodeId"], table_id) for h in (matched_ax[2], matched_ax[3])):
                return False, ()
            if not all(is_desc(c["nodeId"], row_id) for c in (matched_ax[4], matched_ax[5])):
                return False, ()
        return True, backend_ids
    except Exception:
        return False, ()
    finally:
        if obj_id:
            try:
                cdp.send("Runtime.releaseObject", {"objectId": obj_id})
            except Exception:
                pass
        try:
            cdp.detach()
        except Exception:
            pass


def _capture_table_snapshot(
    tab, url: str, query: TableQuery, route_vol: str,
) -> tuple[TableBinding | None, tuple[Any, ...] | None, str | None, int, int]:
    """Run one complete, self-contained table verification pass + return evidence identity tuple."""
    disc = tab.evaluate(_DISCOVER_TABLE_JS, [query.key, query.field, query.value])
    cand_tables = int(disc.get("candidate_tables", 0))
    match_tables = int(disc.get("matching_tables", 0))
    if not disc.get("ok"):
        return None, None, str(disc.get("reason", "no_matching_table")), cand_tables, match_tables

    if route_vol == "high":
        return None, None, "high_volatility_table_route", cand_tables, match_tables

    headers = tuple(disc["headers"])
    rows = [tuple(r) for r in disc["rows"]]
    key_col = int(disc["keyCol"])
    field_col = int(disc["fieldCol"])
    row_idx = int(disc["rowIndex"])
    t_idx = int(disc["tableIndex"])
    context_snippets = disc.get("contextSnippets", [])
    ctx_hash = hashlib.sha256("\n".join(context_snippets).encode("utf-8")).hexdigest()

    # Unified literal validation across ALL headers and ALL key-column cells!
    if any(_clean_literal(h) is None or len(h) > _MAX_HEADER_CHARS for h in headers):
        return None, None, "invalid_header_literal", cand_tables, match_tables
    if any(_clean_literal(row[key_col]) is None for row in rows):
        return None, None, "invalid_key_literal", cand_tables, match_tables

    target_ck = _collision_key(rows[row_idx][key_col])
    for pos, row in enumerate(rows):
        if pos != row_idx and _collision_key(row[key_col]) == target_ck:
            return None, None, "ambiguous_duplicate_row", cand_tables, match_tables

    clean_key = _clean_literal(rows[row_idx][key_col])
    clean_ans = _clean_literal(rows[row_idx][field_col])
    if not clean_key or not clean_ans:
        return None, None, "invalid_cell_literal", cand_tables, match_tables

    ctx_err = _check_quantity_and_context(headers, rows, field_col, row_idx, context_snippets)
    if ctx_err:
        return None, None, ctx_err, cand_tables, match_tables

    vis = tab.evaluate(_VERIFY_TABLE_VISIBILITY_JS, [t_idx, key_col, field_col, row_idx])
    if not vis.get("ok"):
        return None, None, str(vis.get("reason", "hidden_or_occluded")), cand_tables, match_tables
    if (
        vis.get("url") != url
        or vis["keyThText"] != headers[key_col]
        or vis["fieldThText"] != headers[field_col]
        or vis["keyTdText"] != clean_key
        or vis["fieldTdText"] != clean_ans
    ):
        return None, None, "unstable_dom", cand_tables, match_tables

    ax_ok, backend_ids = _verify_cdp_ax_table(
        tab, t_idx, row_idx, key_col, field_col,
        vis["keyThText"], vis["fieldThText"], vis["keyTdText"], vis["fieldTdText"],
    )
    if not ax_ok:
        return None, None, "ax_mismatch", cand_tables, match_tables

    binding = TableBinding(
        url=url,
        structure="html_table",
        headers=headers,
        key_column=key_col,
        field_column=field_col,
        row_index=row_idx,
        key_label=headers[key_col],
        key_value=clean_key,
        field_label=headers[field_col],
        answer=clean_ans,
        route_volatility=route_vol,
        reusable=True,
        ax_verified=True,
        visibility_verified=True,
        stability_verified=False,  # Set True ONLY after second independent pass matches!
        captured_at=0.0,
    )
    evidence_id = (t_idx, len(rows), backend_ids, ctx_hash)
    return binding, evidence_id, None, cand_tables, match_tables


def _capture_ranked_snapshot(
    tab, url: str, rank_num: int, route_vol: str,
) -> tuple[RankedBinding | None, tuple[Any, ...] | None, str | None]:
    """Run one complete, self-contained ranked-list verification pass + return evidence identity tuple."""
    ranked = tab.evaluate(_DISCOVER_AND_VERIFY_RANKED_JS, [rank_num])
    if not ranked.get("ok"):
        return None, None, str(ranked.get("reason", "no_matching_ranked_item"))
    if ranked.get("url") != url:
        return None, None, "unstable_dom"
    clean_title = _clean_literal(ranked["titleText"])
    if not clean_title or _placeholder_line(clean_title):
        return None, None, "invalid_cell_literal"

    root_idx = int(ranked["rootIndex"])
    item_idx = int(ranked["itemIndex"])
    title_sel_idx = int(ranked["titleSelectorIdx"])
    ax_ok, backend_ids = _verify_cdp_ax_ranked(
        tab,
        ranked["seriesKind"],
        root_idx,
        item_idx,
        title_sel_idx,
        ranked["observedOrdinal"],
        clean_title,
    )
    if not ax_ok:
        return None, None, "ax_mismatch"

    binding = RankedBinding(
        url=url,
        structure="ranked_list",
        series_kind=ranked["seriesKind"],
        series_length=int(ranked["seriesLength"]),
        observed_ordinal=ranked["observedOrdinal"],
        item_index=item_idx,
        answer=clean_title,
        route_volatility=route_vol,
        reusable=False,
        ax_verified=True,
        visibility_verified=True,
        stability_verified=False,
        captured_at=0.0,
    )
    evidence_id = (ranked["seriesKind"], root_idx, item_idx, title_sel_idx, backend_ids)
    return binding, evidence_id, None


def native_lookup(
    goal: str,
    *,
    allowed_urls: frozenset[str] | None = None,
    timeout_s: float = 15.0,
    allow_local: bool = False,
    allow_ranked_list: bool = True,
    allow_volatile_one_shot: bool = False,
    settle_ms: int = _SETTLE_MS,
    document_observer: Callable[[dict[str, Any]], None] | None = None,
) -> NativeLookupResult:
    """Execute one fresh, anonymous, model-free native Compass lookup on a live page.

    ``allow_volatile_one_shot`` must be explicitly enabled to allow fresh, non-reusable
    ranked-list observations on routes classified as high-volatility (e.g., public feeds).
    Personalized/account pages are ALWAYS refused regardless of this flag.
    """
    started = time.monotonic()
    deadline = started + timeout_s

    def abstain(
        reason: str,
        *,
        url: str = "",
        final_url: str = "",
        http_status: int | None = None,
        document_bytes: int = 0,
        route_vol: str = "unknown",
        ss_req: int = 0,
        ss_loaded: int = 0,
        ss_failed: int = 0,
        cand_tables: int = 0,
        match_tables: int = 0,
        error_category: str | None = None,
    ) -> NativeLookupResult:
        trace = LookupTrace(
            url=url,
            final_url=final_url,
            http_status=http_status,
            document_bytes=document_bytes,
            route_volatility=route_vol,
            resource_policy=_RESOURCE_POLICY,
            stylesheets_requested=ss_req,
            stylesheets_loaded=ss_loaded,
            stylesheets_failed=ss_failed,
            candidate_tables=cand_tables,
            matching_tables=match_tables,
            elapsed_ms=round((time.monotonic() - started) * 1000, 2),
            error_category=error_category,
            rejection_reason=reason,
        )
        return NativeLookupResult(status="abstained", answer=None, binding=None, reason=reason, trace=trace)

    if timeout_s <= 0:
        return abstain("deadline_exceeded", error_category="timeout")
    if settle_ms <= 0:
        return abstain("invalid_settle_window")

    query = parse_strict_lookup_query(goal)
    if query is None or query.key is None:
        return abstain("query_parse_failed")

    url = query.url
    route_vol = volatility(url)
    if _blocked_url(url) or (allowed_urls is not None and url not in allowed_urls):
        return abstain("blocked_or_unapproved_url", url=url, route_vol=route_vol)

    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    is_local = allow_local and host in {"127.0.0.1", "localhost"}
    if not is_local and parts.scheme != "https":
        return abstain("blocked_or_unapproved_url", url=url, route_vol=route_vol)

    web = Web(url if is_local else "", read_only=True, deadline=deadline)
    origin = parts[:2]

    def visit(browser) -> NativeLookupResult:
        web._allowed(url)
        context = browser.new_context(
            viewport={"width": 1280, "height": 900},
            service_workers="block",
            accept_downloads=False,
            java_script_enabled=True,
        )
        ss_req_ids: set[int] = set()
        ss_loaded_ids: set[int] = set()
        ss_failed_ids: set[int] = set()
        ss_log: list[dict[str, Any]] = []

        def root_req_id(req) -> int:
            cur = req
            while getattr(cur, "redirected_from", None) is not None:
                cur = cur.redirected_from
            return id(cur)

        def ss_counts() -> tuple[int, int, int]:
            return len(ss_req_ids), len(ss_loaded_ids), len(ss_failed_ids)

        try:
            def route_handler(route):
                req = route.request
                rurl = req.url
                rparts = urlsplit(rurl)
                if req.method != "GET":
                    return route.abort()
                if req.resource_type == "document":
                    if rurl == url:
                        return route.continue_()
                    return route.abort()
                if req.resource_type == "stylesheet":
                    rid = root_req_id(req)
                    ss_req_ids.add(rid)
                    rhost = (rparts.hostname or "").lower()
                    if rparts.scheme in ("http", "https") and rhost:
                        if is_local and rparts[:2] == origin:
                            return route.continue_()
                        try:
                            if rparts.scheme == "https":
                                public_addresses(rhost)
                                return route.continue_()
                        except Exception:
                            pass
                    ss_failed_ids.add(rid)
                    ss_log.append({"url": rurl, "status": "aborted_by_policy"})
                    return route.abort()
                if req.resource_type in ("font", "script") and rparts[:2] == origin:
                    return route.continue_()
                return route.abort()

            context.route("**/*", route_handler)
            context.route_web_socket("**/*", lambda ws: ws.close())
            tab = context.new_page()

            def on_response(resp):
                req = resp.request
                if req.resource_type == "stylesheet":
                    rid = root_req_id(req)
                    ss_req_ids.add(rid)
                    rmime = resp.headers.get("content-type", "").split(";")[0].strip().lower()
                    ss_log.append({"url": resp.url, "status": resp.status, "mime": rmime})
                    # Only HTTP 200 with text/css proves a stylesheet actually resolved (never HTML 404/notfound redirects!)
                    if resp.status == 200 and rmime == "text/css":
                        ss_loaded_ids.add(rid)
                    elif resp.status >= 400 or (200 <= resp.status < 300 and rmime != "text/css"):
                        ss_failed_ids.add(rid)

            def on_failed(req):
                if req.resource_type == "stylesheet":
                    rid = root_req_id(req)
                    ss_req_ids.add(rid)
                    if rid not in ss_failed_ids:
                        ss_failed_ids.add(rid)
                        ss_log.append({"url": req.url, "status": "request_failed"})

            tab.on("response", on_response)
            tab.on("requestfailed", on_failed)

            response = tab.goto(url, wait_until="load", timeout=web._left(timeout_s) * 1000)
            ss_req, ss_loaded, ss_failed = ss_counts()
            if response is None:
                return abstain("fetch_or_redirect_failed", url=url, route_vol=route_vol, error_category="transport")

            final_url = tab.url
            status_code = response.status
            mime = response.headers.get("content-type", "").split(";")[0].strip().lower()
            raw_body = b""
            try:
                raw_body = response.body()
            except Exception:
                raw_body = b""
            if document_observer is not None:
                document_observer({
                    "url": url,
                    "response_url": response.url,
                    "final_url": final_url,
                    "http_status": status_code,
                    "redirected": response.request.redirected_from is not None,
                    "headers": dict(response.headers),
                    "body": raw_body,
                    "stylesheets": list(ss_log),
                })
            if (status_code != 200 or response.request.redirected_from is not None
                    or "refresh" in response.headers or response.url != url or final_url != url
                    or mime != "text/html"):
                return abstain(
                    "fetch_or_redirect_failed", url=url, final_url=final_url,
                    http_status=status_code, route_vol=route_vol,
                    ss_req=ss_req, ss_loaded=ss_loaded, ss_failed=ss_failed,
                )

            doc_bytes = len(raw_body)
            if doc_bytes > _MAX_DOC_BYTES:
                return abstain(
                    "document_too_large", url=url, final_url=final_url,
                    http_status=status_code, document_bytes=doc_bytes, route_vol=route_vol,
                    ss_req=ss_req, ss_loaded=ss_loaded, ss_failed=ss_failed,
                )

            # Fail closed unless EVERY requested stylesheet resolved cleanly to HTTP 200 text/css!
            if ss_failed > 0 or ss_loaded != ss_req:
                return abstain(
                    "stylesheet_load_failed", url=url, final_url=final_url,
                    http_status=status_code, document_bytes=doc_bytes, route_vol=route_vol,
                    ss_req=ss_req, ss_loaded=ss_loaded, ss_failed=ss_failed,
                )

            page_text_1 = tab.evaluate("() => (document.title || '') + '\\n' + (document.body ? document.body.innerText : '')")
            if is_personalized_page(page_text_1):
                return abstain(
                    "personalized_page", url=url, final_url=final_url,
                    http_status=status_code, document_bytes=doc_bytes, route_vol=route_vol,
                    ss_req=ss_req, ss_loaded=ss_loaded, ss_failed=ss_failed,
                )

            # --- Path A: Native HTML <th> Table Contract (TWO complete independent passes!) ---
            snap1, ev1, err1, cand_t, match_t = _capture_table_snapshot(tab, url, query, route_vol)
            if snap1 is not None:
                tab.wait_for_timeout(settle_ms)
                ss_req, ss_loaded, ss_failed = ss_counts()
                page_text_2 = tab.evaluate("() => (document.title || '') + '\\n' + (document.body ? document.body.innerText : '')")
                if is_personalized_page(page_text_2):
                    return abstain(
                        "personalized_page", url=url, final_url=final_url,
                        http_status=status_code, document_bytes=doc_bytes, route_vol=route_vol,
                        ss_req=ss_req, ss_loaded=ss_loaded, ss_failed=ss_failed,
                        cand_tables=cand_t, match_tables=match_t,
                    )
                snap2, ev2, err2, cand_t2, match_t2 = _capture_table_snapshot(tab, url, query, route_vol)
                ss_req, ss_loaded, ss_failed = ss_counts()
                if (
                    snap2 is None or snap2 != snap1 or ev2 != ev1
                    or cand_t2 != cand_t or match_t2 != match_t
                    or ss_failed > 0 or ss_loaded != ss_req
                ):
                    return abstain(
                        "unstable_dom", url=url, final_url=final_url,
                        http_status=status_code, document_bytes=doc_bytes, route_vol=route_vol,
                        ss_req=ss_req, ss_loaded=ss_loaded, ss_failed=ss_failed,
                        cand_tables=cand_t2, match_tables=match_t2,
                    )
                if time.monotonic() >= deadline:
                    return abstain("deadline_exceeded", url=url, final_url=final_url, http_status=status_code,
                                   route_vol=route_vol, error_category="timeout")

                binding = TableBinding(
                    url=snap2.url, structure=snap2.structure, headers=snap2.headers,
                    key_column=snap2.key_column, field_column=snap2.field_column,
                    row_index=snap2.row_index, key_label=snap2.key_label,
                    key_value=snap2.key_value, field_label=snap2.field_label,
                    answer=snap2.answer, route_volatility=route_vol, reusable=True,
                    ax_verified=True, visibility_verified=True, stability_verified=True,
                    captured_at=time.time(),
                )
                trace = LookupTrace(
                    url=url, final_url=final_url, http_status=status_code,
                    document_bytes=doc_bytes, route_volatility=route_vol,
                    resource_policy=_RESOURCE_POLICY, stylesheets_requested=ss_req,
                    stylesheets_loaded=ss_loaded, stylesheets_failed=ss_failed,
                    candidate_tables=cand_t, matching_tables=match_t,
                    elapsed_ms=round((time.monotonic() - started) * 1000, 2),
                    error_category=None, rejection_reason=None,
                )
                return NativeLookupResult(status="answer", answer=binding.answer, binding=binding, reason=None, trace=trace)

            # --- Path B: Separate Generic Ranked-List Contract (TWO complete independent passes!) ---
            if (allow_ranked_list
                    and err1 == "no_matching_table"
                    and query.key.casefold() in _RANK_KEYS
                    and query.field.casefold() in _TITLE_FIELDS
                    and re.fullmatch(r"[1-9]\d{0,3}", query.value)):
                if route_vol == "high" and not allow_volatile_one_shot:
                    return abstain(
                        "high_volatility_route_requires_one_shot_opt_in",
                        url=url, final_url=final_url, http_status=status_code,
                        document_bytes=doc_bytes, route_vol=route_vol,
                        ss_req=ss_req, ss_loaded=ss_loaded, ss_failed=ss_failed,
                        cand_tables=cand_t, match_tables=match_t,
                    )
                rank_num = int(query.value)
                r1, rev1, r_err1 = _capture_ranked_snapshot(tab, url, rank_num, route_vol)
                if r1 is None:
                    return abstain(
                        r_err1 or "no_matching_ranked_item",
                        url=url, final_url=final_url, http_status=status_code,
                        document_bytes=doc_bytes, route_vol=route_vol,
                        ss_req=ss_req, ss_loaded=ss_loaded, ss_failed=ss_failed,
                        cand_tables=cand_t, match_tables=match_t,
                    )
                tab.wait_for_timeout(settle_ms)
                ss_req, ss_loaded, ss_failed = ss_counts()
                page_text_2 = tab.evaluate("() => (document.title || '') + '\\n' + (document.body ? document.body.innerText : '')")
                if is_personalized_page(page_text_2):
                    return abstain(
                        "personalized_page", url=url, final_url=final_url,
                        http_status=status_code, document_bytes=doc_bytes, route_vol=route_vol,
                        ss_req=ss_req, ss_loaded=ss_loaded, ss_failed=ss_failed,
                        cand_tables=cand_t, match_tables=match_t,
                    )
                # Also repeat prerequisite table discovery on pass 2 so newly hydrated tables cannot be bypassed!
                disc2 = tab.evaluate(_DISCOVER_TABLE_JS, [query.key, query.field, query.value])
                r2, rev2, _ = _capture_ranked_snapshot(tab, url, rank_num, route_vol)
                ss_req, ss_loaded, ss_failed = ss_counts()
                if (
                    r2 is None or r2 != r1 or rev2 != rev1
                    or disc2.get("ok") or disc2.get("reason") != "no_matching_table"
                    or int(disc2.get("candidate_tables", -1)) != cand_t
                    or ss_failed > 0 or ss_loaded != ss_req
                ):
                    return abstain(
                        "unstable_dom", url=url, final_url=final_url,
                        http_status=status_code, document_bytes=doc_bytes, route_vol=route_vol,
                        ss_req=ss_req, ss_loaded=ss_loaded, ss_failed=ss_failed,
                        cand_tables=cand_t, match_tables=match_t,
                    )
                if time.monotonic() >= deadline:
                    return abstain("deadline_exceeded", url=url, final_url=final_url, http_status=status_code,
                                   route_vol=route_vol, error_category="timeout")

                binding = RankedBinding(
                    url=r2.url, structure="ranked_list", series_kind=r2.series_kind,
                    series_length=r2.series_length, observed_ordinal=r2.observed_ordinal,
                    item_index=r2.item_index, answer=r2.answer,
                    route_volatility=route_vol, reusable=False,
                    ax_verified=True, visibility_verified=True, stability_verified=True,
                    captured_at=time.time(),
                )
                trace = LookupTrace(
                    url=url, final_url=final_url, http_status=status_code,
                    document_bytes=doc_bytes, route_volatility=route_vol,
                    resource_policy=_RESOURCE_POLICY, stylesheets_requested=ss_req,
                    stylesheets_loaded=ss_loaded, stylesheets_failed=ss_failed,
                    candidate_tables=cand_t, matching_tables=match_t,
                    elapsed_ms=round((time.monotonic() - started) * 1000, 2),
                    error_category=None, rejection_reason=None,
                )
                return NativeLookupResult(status="answer", answer=binding.answer, binding=binding, reason=None, trace=trace)

            return abstain(
                err1 or "no_matching_table",
                url=url, final_url=final_url, http_status=status_code,
                document_bytes=doc_bytes, route_vol=route_vol,
                ss_req=ss_req, ss_loaded=ss_loaded, ss_failed=ss_failed,
                cand_tables=cand_t, match_tables=match_t,
            )
        except TimeoutError:
            ss_req, ss_loaded, ss_failed = ss_counts()
            return abstain("deadline_exceeded", url=url, route_vol=route_vol,
                           ss_req=ss_req, ss_loaded=ss_loaded, ss_failed=ss_failed,
                           error_category="timeout")
        except Exception as exc:
            ss_req, ss_loaded, ss_failed = ss_counts()
            return abstain(
                f"verifier_error:{type(exc).__name__}", url=url, route_vol=route_vol,
                ss_req=ss_req, ss_loaded=ss_loaded, ss_failed=ss_failed,
                error_category="browser_or_verifier",
            )
        finally:
            try:
                context.close()
            except Exception:
                pass

    thread = BrowserThread.shared()
    try:
        future = thread.submit(visit)
        future.add_done_callback(lambda _: thread.done())
        result = future.result(timeout=web._left(timeout_s))
        if time.monotonic() >= deadline and result.status == "answer":
            return abstain("deadline_exceeded", url=url, route_vol=route_vol, error_category="timeout")
        return result
    except TimeoutError:
        return abstain("deadline_exceeded", url=url, route_vol=route_vol, error_category="timeout")
    except Exception as exc:
        return abstain(
            f"transport_error:{type(exc).__name__}", url=url, route_vol=route_vol,
            error_category="transport",
        )
