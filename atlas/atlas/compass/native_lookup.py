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
from html import unescape
from typing import Any
from urllib.parse import urlsplit

from .connector import _blocked_url
from .native_lookup_types import (
    LookupTrace,
    NativeLookupResult,
    RankedBinding,
    TableBinding,
    VerifiedBinding,
)
from .pagedoc import squash
from .pageweb import BrowserThread, Web, _placeholder_line, fetch_public_only
from .safety import external_commit_intent
from .table_query import TableQuery, parse_table_query, valid_table_query
from .volatility import _FOR_YOU, _HIGH_PAGE, _PERSONAL, volatility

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
    r"\b(?:price|pricing|cost|amount|fee|fare|msrp|tariff|rate(?!\s+limit\b)|salary|budget|revenue)\b",
    re.I,
)
_RATE_HEADER = re.compile(
    r"\b(?:rate\s+limit|throughput|qps|rps|rpm|requests?\s+per\s+(?:sec(?:ond)?|min(?:ute)?|hour))\b",
    re.I,
)
_MEASURE_HEADER = re.compile(
    r"\b(?:mass|weight|length|height|width|depth|distance|volume|area|speed|velocity|"
    r"power|energy|temp|temperature|duration|latency|capacity|frequency|bandwidth|"
    r"rate\s+limit|throughput|qps|rps|rpm)\b",
    re.I,
)
_SEMANTIC_HEADER_DIMS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("currency", _MONEY_HEADER),
    ("rate", _RATE_HEADER),
    ("mass", re.compile(r"\b(?:mass|weight)\b", re.I)),
    ("length", re.compile(r"\b(?:length|height|width|depth|distance)\b", re.I)),
    ("time", re.compile(r"\b(?:duration|latency)\b", re.I)),
    ("power", re.compile(r"\b(?:power)\b", re.I)),
    ("frequency", re.compile(r"\b(?:frequency)\b", re.I)),
    ("data", re.compile(r"\b(?:capacity|bandwidth)\b", re.I)),
    ("temperature", re.compile(r"\b(?:temp|temperature)\b", re.I)),
    ("volume", re.compile(r"\b(?:volume)\b", re.I)),
    ("area", re.compile(r"\b(?:area)\b", re.I)),
    ("speed", re.compile(r"\b(?:speed|velocity)\b", re.I)),
    ("energy", re.compile(r"\b(?:energy)\b", re.I)),
)
_KNOWN_UNIT_DIM = {
    "$": ("currency", "USD"), "USD": ("currency", "USD"),
    "\u00a3": ("currency", "GBP"), "GBP": ("currency", "GBP"),
    "\u20ac": ("currency", "EUR"), "EUR": ("currency", "EUR"),
    "\u00a5": ("currency", "JPY"), "JPY": ("currency", "JPY"),
    "CAD": ("currency", "CAD"), "AUD": ("currency", "AUD"),
    "%": ("percent", "%"),
    "req/s": ("rate", "req/s"), "req/sec": ("rate", "req/s"),
    "req/min": ("rate", "req/min"), "req/hr": ("rate", "req/hr"), "req/h": ("rate", "req/hr"),
    "requests/s": ("rate", "req/s"), "requests/sec": ("rate", "req/s"),
    "requests/min": ("rate", "req/min"), "requests/hr": ("rate", "req/hr"),
    "ops/s": ("rate", "ops/s"), "ops/sec": ("rate", "ops/s"), "ops/min": ("rate", "ops/min"),
    "rps": ("rate", "rps"), "qps": ("rate", "qps"), "rpm": ("rate", "rpm"),
    "MW": ("power", "MW"), "mW": ("power", "mW"), "kW": ("power", "kW"), "GW": ("power", "GW"),
    "kg": ("mass", "kg"), "g": ("mass", "g"), "mg": ("mass", "mg"),
    "km": ("length", "km"), "m": ("length", "m"), "cm": ("length", "cm"), "mm": ("length", "mm"),
    "ms": ("time", "ms"), "s": ("time", "s"),
    "Hz": ("frequency", "Hz"), "kHz": ("frequency", "kHz"), "MHz": ("frequency", "MHz"), "GHz": ("frequency", "GHz"),
    "KB": ("data", "KB"), "MB": ("data", "MB"), "GB": ("data", "GB"), "TB": ("data", "TB"),
}
_HEADER_PAREN_ANY = re.compile(r"\(\s*([^()]{1,24})\s*\)")
_RATE_UNITS_PAT = (
    r"requests/sec|requests/min|requests/hr|requests/s|"
    r"req/sec|req/min|req/hr|req/s|req/h|"
    r"ops/sec|ops/min|ops/s|rps|qps|rpm"
)
_HEADER_UNIT_BARE = re.compile(
    rf"(?<![A-Za-z0-9])([$\u00a3\u20ac\u00a5]|{_RATE_UNITS_PAT}|USD|EUR|GBP|CAD|AUD|JPY|CHF|MW|mW|kW|GW|kg|mg|km|cm|mm|ms|Hz|kHz|MHz|GHz|KB|MB|GB|TB)(?![A-Za-z0-9])"
)
_HEADER_UNIT_BARE_QTY = re.compile(
    rf"(?<![A-Za-z0-9])([$\u00a3\u20ac\u00a5]|{_RATE_UNITS_PAT}|USD|EUR|GBP|CAD|AUD|JPY|CHF|MW|mW|kW|GW|kg|mg|g|km|cm|mm|m|ms|s|Hz|kHz|MHz|GHz|KB|MB|GB|TB)(?![A-Za-z0-9])"
)
_HEADER_RATE_PHRASE = (
    (re.compile(r"\brequests?\s+per\s+sec(?:ond)?\b", re.I), ("rate", "req/s")),
    (re.compile(r"\brequests?\s+per\s+min(?:ute)?\b", re.I), ("rate", "req/min")),
    (re.compile(r"\brequests?\s+per\s+hour\b", re.I), ("rate", "req/hr")),
)
_QUANTITY_VAL = re.compile(
    r"^([+-]?)\s*([$\u00a3\u20ac\u00a5]|(?:USD|EUR|GBP|CAD|AUD|JPY)\s+)?"
    r"([0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?)"
    rf"(?:\s*(%|{_RATE_UNITS_PAT}|USD|EUR|GBP|CAD|AUD|JPY|MW|mW|kW|GW|kg|g|mg|km|m|cm|mm|ms|s|Hz|kHz|MHz|GHz|KB|MB|GB|TB))?$"
)
_UNKNOWN_NUM_UNIT = re.compile(
    r"^(?:[A-Za-z\u00b0\u00b5\u03bc\u03a9]{1,6}\s+[+-]?[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?|"
    r"[+-]?[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?\s*[A-Za-z\u00b0\u00b5\u03bc\u03a9][A-Za-z0-9\u00b0/^_-]{0,11})$"
)
_SCALE_OR_UNIT_QUALIFIER = re.compile(
    r"\b(?:per\s+\d+\s+units?|in\s+(?:cents|pence|(?:[a-z]{3}\s+)?(?:thousands|millions|billions))|"
    r"(?:usd|eur|gbp|cad|aud)\s+(?:thousands|millions|billions)|"
    r"(?:case|pack|box|lot|bundle)\s+of\s+\d+|"
    r"x\s*\d+\s*multiplier|scale\s*factor)\b",
    re.I,
)
_GLOBAL_STALE_NOTICE = re.compile(
    r"\b(?:archived\s+(?:table|data|version|prices?)|"
    r"historical\s+(?:only|archive|prices?|data)|no\s+longer\s+(?:valid|current|accurate)|"
    r"superseded\s+by|correction\s+notice|errata)\b",
    re.I,
)
_STALE_NOTICE = re.compile(
    r"\b(?:obsolet(?:e|ed)|superseded|discontinued|deprecated|"
    r"archived\s+(?:table|data|version|prices?)|"
    r"historical\s+(?:only|archive|prices?|data)|no\s+longer\s+(?:valid|current|accurate)|"
    r"replaced\s+by|withdrawn|correction\s+notice|errata)\b",
    re.I,
)
_LOOKALIKE = str.maketrans({"0": "o", "1": "l", "i": "l", " ": "", "-": ""})
_INVISIBLE_CHARS = frozenset("\u115f\u1160\u2800\u3164\uffa0\u200b\u200c\u200d\ufeff\u00ad")

_HARD_PERSONAL_RE = re.compile(
    r"\b(?:your (?:feed|timeline|account)|personal(?:is|iz)ed|"
    r"sign out|log out|welcome back|"
    r"(?:recommended|just|picked|selected|tailored|curated)\s+for\s+you|"
    r"based on your|your (?:interests|activity|history|preferences))\b",
    re.I,
)
_PROSE_SENSITIVE_RE = re.compile(r"\b(?:for you|results for|recommended for|search results)\b", re.I)
_SENTENCE_DISQUALIFIER_RE = re.compile(
    r"\b(?:your|personal(?:is|iz)\w*|curated|tailored|customized|picked|selected|"
    r"stories|top\s+items|recent\s+results|results\s+for:|search\s+results\s+for|"
    r"query|matching|filter(?:ed|ing)?|account|profile|inbox|feed|timeline)\b",
    re.I,
)
_CLI_PLACEHOLDER_YOUR_RE = re.compile(r"<your\s+[a-z0-9 _-]{1,40}>", re.I)
_PRE_PROSE_WORDS_RE = re.compile(r"(?:[A-Za-z0-9_'\"`<>./()-]+[,;:()]?\s+){3,}$")
_PRE_RECOMMENDED_WORDS_RE = re.compile(r"(?:[A-Za-z0-9_'\"`<>./()-]+[,;:()]?\s+){2,}$")
_FOR_YOU_POST_RE = re.compile(
    r"^(?:[.,;:)](?:\s|$|\))|\s+to\s+[a-z]+\b|\s+automatically(?:[.,;:]|\s|$))"
)
_RECOMMENDED_PRE_RE = re.compile(r"\b(?:is|are|be|been|not|generally|especially|strongly|only|also)\s+$", re.I)
_RECOMMENDED_POST_RE = re.compile(
    r"^\s+(?:[a-z]+ing\b|(?:internal|general|production|public|most|all|pure|simple|basic|small|large|"
    r"high|low|long|short|new|old|use|usage|better|best|typical|standard|normal|default|common|regular|"
    r"safe|secure|fast|faster|optimal|minimal|maximum|modern|legacy|dedicated|shared|local|remote|direct|"
    r"static|dynamic|CPU|GPU|TCP|UDP|HTTP|TLS|SSL|SQL|API|JSON|XML)\b)"
)
_RESULTS_PRE_RE = re.compile(
    r"\b(?:exact|accurate|optimal|sub-optimal|different|same|expected|correct|incorrect|"
    r"gives|give|returns|return|produces|produce|yields|yield|obtains|obtain)\s+(?:the\s+)?$",
    re.I,
)
_RESULTS_POST_RE = re.compile(r"^\s+[a-z][a-z0-9'-]+\s+[a-z][a-z0-9'-]+")
_SENTENCE_START_RESULTS_RE = re.compile(
    r"^Results for\s+(?:all|each|multiple|both|the|every)\s+[a-z][a-z0-9 -]{2,40}\s+"
    r"(?:are|is|will be|can be)\s+[a-z][a-z0-9 ,;-]{4,80}\.$"
)
_SEARCH_RESULTS_POST_RE = re.compile(r"^[.,;:](?:\s|$)")
_CODE_EXAMPLE_SYNTAX_RE = re.compile(
    r"(?:\b(?:def|return|import|from|function|const|let|var|class|template|printf|console)\b|=>|\(\s*[\"'])"
)
_SAFE_BASED_ON_YOUR_SENTENCE_RE = re.compile(
    r"^(?:choose|select|set)\s+(?:the\s+)?"
    r"(?:interval|partition|batch size|timeout|buffer size)\s+"
    r"based on your\s+(?:data volume|workload|input size|throughput)[.:]?$",
    re.I,
)
_TECH_P_PERSONAL_DISQUALIFIER_RE = re.compile(
    r"\b(?:account|profile|activity|history|interests|preferences|feed|timeline|inbox|"
    r"curated|tailored|personal(?:is|iz)\w*|signed\s+in|logged\s+in|sign\s+out|log\s+out|"
    r"welcome\s+back|search\s+results|results\s+for)\b",
    re.I,
)


def is_personalized_page(page_text: str) -> bool:
    """Check plain page text for full volatility live-page personalization/session markers (zero weakening)."""
    normalized = " ".join((page_text or "").split())
    return bool(_HIGH_PAGE.search(normalized) or _FOR_YOU.search(normalized))


_LIVE_PERSONALIZATION_JS = r"""() => {
    const squash = s => String(s || '').replace(/\s+/g, ' ').trim();
    const title = squash(document.title || '');
    const fullText = squash((document.body ? document.body.innerText : '') || '');
    const hardRe = /\b(?:your (?:feed|timeline|account)|personal(?:is|iz)ed|sign out|log out|welcome back|(?:recommended|just|picked|selected|tailored|curated)\s+for\s+you|based on your|your (?:interests|activity|history|preferences))\b/gi;
    const softRe = /\b(?:for you|results for|recommended for|search results)\b/gi;
    // Fast path: zero TreeWalker/visibility overhead when neither regex matches title or fullText.
    const anyTitle = hardRe.test(title) || ((hardRe.lastIndex = 0), softRe.test(title));
    hardRe.lastIndex = 0; softRe.lastIndex = 0;
    const anyBody = hardRe.test(fullText) || ((hardRe.lastIndex = 0), softRe.test(fullText));
    hardRe.lastIndex = 0; softRe.lastIndex = 0;
    if (!anyTitle && !anyBody) {
        return {title, fullText, streamText: fullText, occurrences: []};
    }

    const uiDisallowed = 'nav, header, footer, aside, button, a, h1, h2, h3, h4, h5, h6, title, form, ' +
        '[role=navigation], [role=banner], [role=search], [role=alert], [role=menu], ' +
        '[role=heading], [role=feed], [role=listbox], [role=tab], [role=dialog]';
    const proseAllowed = 'p, li, td, dd, blockquote, pre';
    const skipTags = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE']);
    const blockDisallowedKids = 'table, nav, header, footer, aside, form, dialog, ul, ol, h1, h2, h3, h4, h5, h6';

    const visCache = new WeakMap();
    const isVis = (el) => {
        if (visCache.has(el)) return visCache.get(el);
        const v = el.checkVisibility({opacityProperty: true, visibilityProperty: true});
        visCache.set(el, v);
        return v;
    };
    const rawTextCache = new WeakMap();
    const getRawText = (el) => {
        if (rawTextCache.has(el)) return rawTextCache.get(el);
        const t = String(el.innerText || '');
        rawTextCache.set(el, t);
        return t;
    };
    const blockCache = new WeakMap();
    const blockIds = new WeakMap();
    let nextBlockId = 1;
    const getBlockId = (el) => {
        if (!el) return 0;
        let id = blockIds.get(el);
        if (!id) {
            id = nextBlockId++;
            blockIds.set(el, id);
        }
        return id;
    };
    const findProseBlock = (el) => {
        if (blockCache.has(el)) return blockCache.get(el);
        let res = el.closest(proseAllowed);
        if (!res) {
            const div = el.closest('div');
            if (div && !div.closest(uiDisallowed) && !div.querySelector(blockDisallowedKids)) {
                res = div;
            }
        }
        blockCache.set(el, res);
        return res;
    };

    const spans = [];
    const chunks = [];
    let offset = 0;
    if (document.body) {
        const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
        while (walker.nextNode()) {
            const node = walker.currentNode;
            const rawData = node.data || '';
            if (!rawData.trim()) continue;
            const el = node.parentElement;
            if (!el) continue;
            let p = el, skip = false;
            while (p) {
                if (skipTags.has(p.tagName)) { skip = true; break; }
                p = p.parentElement;
            }
            if (skip || !isVis(el)) continue;
            const norm = squash(rawData);
            if (!norm) continue;
            if (offset > 0) {
                chunks.push(' ');
                offset += 1;
            }
            const start = offset;
            chunks.push(norm);
            offset += norm.length;
            spans.push({start, end: offset, el, node, text: norm});
        }
    }
    const streamText = chunks.join('');
    const occurrences = [];

    const collect = (re, kind) => {
        re.lastIndex = 0;
        let m;
        while ((m = re.exec(streamText)) !== null) {
            const mStart = m.index;
            const mEnd = mStart + m[0].length;
            // Binary search for first span with end > mStart (O(log N) on large manuals!).
            let lo = 0, hi = spans.length;
            while (lo < hi) {
                const mid = (lo + hi) >> 1;
                if (spans[mid].end <= mStart) lo = mid + 1;
                else hi = mid;
            }
            const contributors = [];
            for (let k = lo; k < spans.length; k++) {
                if (spans[k].start >= mEnd) break;
                contributors.push(spans[k]);
            }
            if (!contributors.length) {
                occurrences.push({
                    kind, phrase: m[0], inUi: true, inPreCode: false,
                    hasProseBlock: false, tooLong: false, blockId: 0,
                    blockText: '', localStart: -1, localEnd: -1,
                    rawLocalWindow: '', preText: '', inlineCodeTexts: [],
                    windowText: '', winStart: -1, winEnd: -1,
                });
                continue;
            }
            const inUi = contributors.some(sp => !!sp.el.closest(uiDisallowed));
            const preEls = contributors.map(sp => sp.el.closest('pre'));
            const inPreCode = !inUi && preEls.every(pre => pre !== null && pre === preEls[0]);
            const preEl = inPreCode ? preEls[0] : null;
            const preText = preEl ? getRawText(preEl) : '';
            const blocks = contributors.map(sp => findProseBlock(sp.el));
            const sharedBlock = (!inUi && blocks[0] !== null && blocks.every(b => b === blocks[0])) ? blocks[0] : null;
            const blockId = getBlockId(sharedBlock);
            const rawBlock = sharedBlock ? getRawText(sharedBlock) : '';
            const inlineCodeTexts = (sharedBlock && rawBlock.length <= 10000)
                ? [...sharedBlock.querySelectorAll('code')].map(c => squash(c.innerText || '')).filter(Boolean)
                : [];
            let localWindow = '';
            let localStart = -1;
            let localEnd = -1;
            if (sharedBlock) {
                if (rawBlock.length <= 10000) {
                    localWindow = rawBlock;
                } else {
                    // O(1) slice directly from rendered streamText around the exact occurrence offset.
                    const locSliceStart = Math.max(0, mStart - 400);
                    const locSliceEnd = Math.min(streamText.length, mEnd + 400);
                    localWindow = streamText.slice(locSliceStart, locSliceEnd);
                    localStart = mStart - locSliceStart;
                    localEnd = mEnd - locSliceStart;
                }
            }
            const winSliceStart = Math.max(0, mStart - 160);
            const winSliceEnd = Math.min(streamText.length, mEnd + 160);
            const windowText = streamText.slice(winSliceStart, winSliceEnd);
            const winStart = mStart - winSliceStart;
            const winEnd = mEnd - winSliceStart;
            // For hard occurrences inside <pre>, compute exact column-0 line coordinates inside preEl
            // so long strings before the occurrence can never truncate an opening quote and invert parity.
            let preLineText = '';
            let preLineStart = -1;
            let preLineEnd = -1;
            if (kind === 'hard' && inPreCode && preEl && preText.length <= 40000) {
                const preWalker = document.createTreeWalker(preEl, NodeFilter.SHOW_TEXT);
                const preChunks = [];
                let preOff = 0;
                let occAbsStart = -1;
                let occAbsEnd = -1;
                const firstNode = contributors[0].node;
                const firstSp = contributors[0];
                const relInFirst = Math.max(0, mStart - firstSp.start);
                while (preWalker.nextNode()) {
                    const pn = preWalker.currentNode;
                    const pel = pn.parentElement;
                    if (!pel) continue;
                    let pp = pel, pskip = false;
                    while (pp && pp !== preEl) {
                        if (skipTags.has(pp.tagName)) { pskip = true; break; }
                        pp = pp.parentElement;
                    }
                    if (pskip || !isVis(pel)) continue;
                    const rawP = String(pn.data || '');
                    if (pn === firstNode && occAbsStart === -1) {
                        // Map squashed offset within firstNode back to rawP offset.
                        let normPos = 0, rawIdx = 0;
                        while (rawIdx < rawP.length && /\s/.test(rawP[rawIdx])) rawIdx++;
                        let prevWs = false;
                        while (rawIdx < rawP.length && normPos < relInFirst) {
                            const isW = /\s/.test(rawP[rawIdx]);
                            if (isW) {
                                if (!prevWs) normPos++;
                                prevWs = true;
                            } else {
                                normPos++;
                                prevWs = false;
                            }
                            rawIdx++;
                        }
                        while (rawIdx < rawP.length && /\s/.test(rawP[rawIdx])) rawIdx++;
                        occAbsStart = preOff + rawIdx;
                    }
                    preChunks.push(rawP);
                    preOff += rawP.length;
                }
                const fullPreRaw = preChunks.join('');
                if (occAbsStart >= 0) {
                    const tail = fullPreRaw.slice(occAbsStart);
                    const pm = tail.match(new RegExp('^' + m[0].replace(/[.*+?^${}()|[\]\\]/g, '\\$&').replace(/\s+/g, '\\s+'), 'i'));
                    if (pm) {
                        occAbsEnd = occAbsStart + pm[0].length;
                        const lineStart = fullPreRaw.lastIndexOf('\n', Math.max(0, occAbsStart - 1)) + 1;
                        let lineEnd = fullPreRaw.indexOf('\n', occAbsEnd);
                        if (lineEnd === -1) lineEnd = fullPreRaw.length;
                        if (lineEnd - lineStart <= 2000) {
                            preLineText = fullPreRaw.slice(lineStart, lineEnd);
                            preLineStart = occAbsStart - lineStart;
                            preLineEnd = occAbsEnd - lineStart;
                        }
                    }
                }
            }
            const isPlainTechnicalP = (
                kind === 'hard'
                && !inUi
                && !inPreCode
                && contributors.length === 1
                && sharedBlock !== null
                && sharedBlock.tagName === 'P'
                && sharedBlock.childNodes.length === 1
                && sharedBlock.childNodes[0] === contributors[0].node
                && contributors[0].node.nodeType === 3
                && !sharedBlock.closest(
                    'table, thead, tbody, tfoot, tr, td, th, form, pre, code, [role], '
                    + 'nav, header, footer, aside, button, a, label, dialog, [contenteditable], [tabindex]'
                )
                && rawBlock.length <= 600
            );
            const techPStart = isPlainTechnicalP ? (mStart - contributors[0].start) : -1;
            const techPEnd = isPlainTechnicalP ? (mEnd - contributors[0].start) : -1;
            occurrences.push({
                kind,
                phrase: m[0],
                inUi,
                inPreCode,
                isPlainTechnicalP,
                techPStart,
                techPEnd,
                preTooLong: preText.length > 40000,
                preText: preText.slice(0, 4000),
                preLineText,
                preLineStart,
                preLineEnd,
                hasProseBlock: sharedBlock !== null,
                tooLong: false,
                blockId,
                blockText: localStart >= 0 ? localWindow : squash(localWindow),
                localStart,
                localEnd,
                rawLocalWindow: inPreCode ? preText.slice(0, 4000) : localWindow,
                inlineCodeTexts,
                windowText,
                winStart,
                winEnd,
            });
        }
    };

    collect(hardRe, 'hard');
    collect(softRe, 'soft');
    return {title, fullText, streamText, occurrences};
}"""


def _sentence_slice(text: str, start: int, end: int) -> tuple[str, int, int]:
    """Return (sentence_text, local_start, local_end) strictly bounded by sentence punctuation."""
    s_start = 0
    for idx in range(start - 1, -1, -1):
        if text[idx] in ".!?\n":
            s_start = idx + 1
            break
    s_end = len(text)
    for idx in range(end, len(text)):
        if text[idx] in ".!?\n":
            s_end = idx + 1
            break
    return text[s_start:s_end], start - s_start, end - s_start


def _is_safe_prose_occurrence(
    phrase: str,
    sent: str,
    lstart: int,
    lend: int,
    inline_codes: list[str] | None = None,
    *,
    in_pre_code: bool = False,
    raw_local_window: str = "",
) -> bool:
    if phrase != phrase.lower():
        if phrase == "Results for":
            sent_for_disq_cap = sent
            if not _SENTENCE_DISQUALIFIER_RE.search(sent_for_disq_cap):
                norm_s = " ".join(sent.split())
                if lstart <= 1 and _SENTENCE_START_RESULTS_RE.fullmatch(norm_s):
                    return True
        return False
    prefix = sent[:lstart]
    suffix = sent[lend:]
    # Mask explicit angle-bracket CLI placeholders (e.g. `<your dev command>`) ONLY when
    # that exact placeholder came from an inline <code> element inside the prose block.
    sent_for_disq = sent
    for code_txt in (inline_codes or ()):
        if _CLI_PLACEHOLDER_YOUR_RE.search(code_txt) and code_txt in sent_for_disq:
            masked_code = _CLI_PLACEHOLDER_YOUR_RE.sub("<cli_arg>", code_txt)
            sent_for_disq = sent_for_disq.replace(code_txt, masked_code)
    if _SENTENCE_DISQUALIFIER_RE.search(sent_for_disq):
        return False
    if phrase == "recommended for":
        return bool(
            _PRE_RECOMMENDED_WORDS_RE.search(prefix)
            and _RECOMMENDED_PRE_RE.search(prefix)
            and _RECOMMENDED_POST_RE.match(suffix)
        )
    if not _PRE_PROSE_WORDS_RE.search(prefix):
        return False
    if phrase == "for you":
        if _PERSONAL.search(sent_for_disq):
            return False
        if _FOR_YOU_POST_RE.match(suffix):
            return True
        # Permit an inert end-of-line code comment (`// ... for you\n` or `# ... for you\n`) inside `<pre>`
        # ONLY when the exact matched sentence prefix appears on that comment line.
        if in_pre_code and raw_local_window:
            prefix_tail = " ".join(prefix.split())[-24:]
            for line in raw_local_window.splitlines():
                stripped = line.strip()
                norm_line = " ".join(stripped.split())
                if (stripped.startswith(("//", "#", "/*", "*"))
                        and re.search(r"\bfor you\s*$", stripped)
                        and (not prefix_tail or prefix_tail in norm_line)):
                    return True
        return False
    if phrase == "search results":
        return bool(_SEARCH_RESULTS_POST_RE.match(suffix))
    if phrase == "results for":
        return bool(_RESULTS_PRE_RE.search(prefix) and _RESULTS_POST_RE.match(suffix))
    return False


def _exact_occurrence_is_quoted(window_text: str, win_start: int, win_end: int) -> bool:
    """Verify the EXACT slice ``window_text[win_start:win_end]`` lies inside a matching string literal."""
    if (
        not isinstance(win_start, int) or not isinstance(win_end, int)
        or win_start < 0 or win_end <= win_start or win_end > len(window_text)
    ):
        return False
    # Track quote parity from the start of the window (resetting on line breaks) up to win_start.
    active_quote: str | None = None
    open_pos = -1
    i = 0
    while i < win_start:
        ch = window_text[i]
        if ch == "\n":
            active_quote = None
            open_pos = -1
        elif active_quote is not None:
            if ch == "\\" and i + 1 < win_start:
                i += 2
                continue
            if ch == active_quote:
                active_quote = None
                open_pos = -1
        elif ch in ('"', "'"):
            # Do not treat an English apostrophe between letters (e.g. "don't") as a string delimiter.
            prev_alnum = i > 0 and window_text[i - 1].isalnum()
            next_alnum = i + 1 < len(window_text) and window_text[i + 1].isalnum()
            if not (ch == "'" and prev_alnum and next_alnum):
                active_quote = ch
                open_pos = i
        i += 1
    if active_quote is None or win_start - open_pos > 80:
        return False
    # Ensure the phrase itself does not contain an unescaped closing quote or newline.
    if active_quote in window_text[win_start:win_end] or "\n" in window_text[win_start:win_end]:
        return False
    # Must close with the matching quote within 80 chars on the same line.
    limit = min(len(window_text), win_end + 80)
    j = win_end
    while j < limit:
        ch = window_text[j]
        if ch == "\n":
            return False
        if ch == "\\" and j + 1 < limit:
            j += 2
            continue
        if ch == active_quote:
            return True
        j += 1
    return False


def _is_safe_pre_code_hard_occurrence(occ: dict[str, Any]) -> bool:
    """Permit ONLY quoted `"welcome back"` string literals at the exact occurrence on its full `<pre>` line."""
    if occ.get("inUi") or not occ.get("inPreCode") or occ.get("preTooLong"):
        return False
    phrase = (occ.get("phrase") or "").lower()
    if phrase != "welcome back":
        return False
    pre_text = occ.get("preText") or ""
    if not _CODE_EXAMPLE_SYNTAX_RE.search(pre_text):
        return False
    line_text = occ.get("preLineText") or ""
    line_start = occ.get("preLineStart")
    line_end = occ.get("preLineEnd")
    if not line_text or not isinstance(line_start, int) or not isinstance(line_end, int):
        return False
    if " ".join(line_text[line_start:line_end].split()).lower() != phrase:
        return False
    return _exact_occurrence_is_quoted(line_text, line_start, line_end)


def _is_safe_technical_based_on_your_occurrence(occ: dict[str, Any]) -> bool:
    """Permit ONLY a single exact `"based on your"` occurrence inside a plain single-text-node `<p>`
    whose containing sentence full-matches the constrained technical imperative grammar."""
    if occ.get("inUi") or occ.get("inPreCode") or not occ.get("isPlainTechnicalP"):
        return False
    phrase = (occ.get("phrase") or "").lower()
    if phrase != "based on your":
        return False
    block_text = occ.get("blockText") or ""
    if not block_text or len(block_text) > 600:
        return False
    p_start = occ.get("techPStart")
    p_end = occ.get("techPEnd")
    if not isinstance(p_start, int) or not isinstance(p_end, int) or not (0 <= p_start < p_end <= len(block_text)):
        return False
    if " ".join(block_text[p_start:p_end].split()).lower() != phrase:
        return False
    # Must be the ONLY hard marker in the paragraph, with zero soft or personal/session disqualifiers.
    if len(_HARD_PERSONAL_RE.findall(block_text)) != 1:
        return False
    if _PROSE_SENSITIVE_RE.search(block_text) or _TECH_P_PERSONAL_DISQUALIFIER_RE.search(block_text):
        return False
    sent, _ls, _le = _sentence_slice(block_text, p_start, p_end)
    norm_sent = " ".join(sent.split())
    return bool(_SAFE_BASED_ON_YOUR_SENTENCE_RE.fullmatch(norm_sent))


def _classify_live_personalization(info: dict[str, Any]) -> bool:
    """Pure Python per-occurrence classifier over DOM-extracted rendered occurrences (testable directly)."""
    if not isinstance(info, dict):
        return True
    title = info.get("title") or ""
    full_text = info.get("fullText") or ""

    # Title markers ALWAYS veto (never technical prose).
    if _HARD_PERSONAL_RE.search(title) or _PROSE_SENSITIVE_RE.search(title):
        return True

    # New per-occurrence DOM-range attribution path.
    if "occurrences" in info:
        occurrences = info.get("occurrences") or []
        expected_hard = len(_HARD_PERSONAL_RE.findall(full_text))
        expected_soft = len(_PROSE_SENSITIVE_RE.findall(full_text))
        hard_occs = [o for o in occurrences if o.get("kind") == "hard"]
        soft_occs = [o for o in occurrences if o.get("kind") == "soft"]
        # Invariant: every single occurrence in fullText must be accounted for in DOM occurrences.
        if len(hard_occs) < expected_hard or len(soft_occs) < expected_soft:
            return True

        for occ in hard_occs:
            if not (
                _is_safe_pre_code_hard_occurrence(occ)
                or _is_safe_technical_based_on_your_occurrence(occ)
            ):
                return True

        # Track per-DOM-block cursors by `blockId` (never by text string!) and honor exact JS offsets.
        block_cursors: dict[int, int] = {}
        for occ in soft_occs:
            if occ.get("inUi") or not occ.get("hasProseBlock") or occ.get("tooLong"):
                return True
            phrase = occ.get("phrase") or ""
            block_text = occ.get("blockText") or ""
            if not phrase or not block_text:
                return True
            loc_s = occ.get("localStart")
            loc_e = occ.get("localEnd")
            if (
                isinstance(loc_s, int) and isinstance(loc_e, int)
                and 0 <= loc_s < loc_e <= len(block_text)
                and block_text[loc_s:loc_e] == phrase
            ):
                abs_start, abs_end = loc_s, loc_e
            else:
                block_id = occ.get("blockId")
                if not isinstance(block_id, int) or block_id <= 0:
                    return True
                cursor = block_cursors.get(block_id, 0)
                m = re.search(rf"\b{re.escape(phrase)}\b", block_text[cursor:])
                if m is None:
                    return True
                abs_start = cursor + m.start()
                abs_end = cursor + m.end()
                block_cursors[block_id] = abs_end
            sent, lstart, lend = _sentence_slice(block_text, abs_start, abs_end)
            if not _is_safe_prose_occurrence(
                phrase, sent, lstart, lend, occ.get("inlineCodeTexts"),
                in_pre_code=bool(occ.get("inPreCode")),
                raw_local_window=str(occ.get("rawLocalWindow") or ""),
            ):
                return True
        return False

    # Legacy unit-test shape (`proseBlocks` + `unsafeUiHit`) preserved cleanly.
    combined = f"{title}\n{full_text}"
    if _HARD_PERSONAL_RE.search(combined):
        return True
    if info.get("unsafeUiHit"):
        return True

    total_hits = len(_PROSE_SENSITIVE_RE.findall(full_text))
    if total_hits == 0:
        return False

    safe_hits = 0
    for blk in info.get("proseBlocks", []):
        if blk.get("tooLong"):
            return True
        block_text = blk.get("blockText") or ""
        for m in _PROSE_SENSITIVE_RE.finditer(block_text):
            sent, lstart, lend = _sentence_slice(block_text, m.start(), m.end())
            if not _is_safe_prose_occurrence(m.group(0), sent, lstart, lend):
                return True
            safe_hits += 1
    return safe_hits < total_hits


def _is_live_page_personalized(tab) -> bool:
    """DOM-aware live-page personalization check with exact per-occurrence attribution."""
    return _classify_live_personalization(tab.evaluate(_LIVE_PERSONALIZATION_JS))


def parse_strict_lookup_query(goal: str) -> TableQuery | None:
    """Parse an anchored explicit single-lookup query via the single unified table_query grammar."""
    if not isinstance(goal, str) or external_commit_intent(goal):
        return None
    parsed = parse_table_query(goal, allow_quoted_literals=True)
    if parsed is None or parsed.key is None:
        return None
    if parsed.key.casefold() == parsed.field.casefold():
        return None
    return parsed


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
    return _KNOWN_UNIT_DIM.get(tok, ("unknown", tok))


def _extract_header_units(field_header: str, *, all_numeric_col: bool = False) -> tuple[list[tuple[str, str]], bool]:
    """Return (resolved_units, has_unresolved_unit) across ALL parenthesized and bare header unit tokens."""
    units: list[tuple[str, str]] = []
    unresolved = False
    is_qty_hdr = bool(_MONEY_HEADER.search(field_header) or _MEASURE_HEADER.search(field_header))
    bare_pat = _HEADER_UNIT_BARE_QTY if is_qty_hdr else _HEADER_UNIT_BARE

    # Inspect EVERY parenthesized token, including multi-token groups like "(USD EUR)" or "(USD / CHF)".
    stripped = field_header
    for m in _HEADER_PAREN_ANY.finditer(field_header):
        tok = m.group(1).strip()
        if tok in _KNOWN_UNIT_DIM:
            units.append(_KNOWN_UNIT_DIM[tok])
        else:
            primary_tokens = [t for t in re.split(r"[\s,|]+", tok) if t]
            subtokens: list[str] = []
            for pt in primary_tokens:
                if pt in _KNOWN_UNIT_DIM:
                    subtokens.append(pt)
                elif "/" in pt:
                    subtokens.extend(s for s in pt.split("/") if s)
                else:
                    subtokens.append(pt)
            matched_any = False
            treat_unknown_unit = is_qty_hdr or (all_numeric_col and "/" in tok)
            for sub in subtokens:
                if sub in _KNOWN_UNIT_DIM:
                    units.append(_KNOWN_UNIT_DIM[sub])
                    matched_any = True
                elif treat_unknown_unit and re.fullmatch(
                    r"[A-Za-z\u00b0\u00b5\u03bc\u03a9$\u20ac\u00a3\u00a5%][A-Za-z0-9\u00b0^_-]{0,11}", sub
                ):
                    unresolved = True
                    matched_any = True
            if not matched_any and treat_unknown_unit and re.fullmatch(
                r"[A-Za-z\u00b0\u00b5\u03bc\u03a9$\u20ac\u00a3\u00a5%][A-Za-z0-9\u00b0/^_-]{0,11}", tok
            ):
                unresolved = True
        stripped = stripped.replace(m.group(0), " ")

    # Recognize explicit spelled-out rate unit phrases (e.g. "Requests per second").
    for pat, unit_dim in _HEADER_RATE_PHRASE:
        if pat.search(stripped):
            units.append(unit_dim)

    # Also inspect bare unit tokens outside parentheses (e.g. "Price USD EUR", "Mass m", "Duration g").
    for m in bare_pat.finditer(stripped):
        tok = m.group(1).strip()
        if tok in _KNOWN_UNIT_DIM:
            units.append(_KNOWN_UNIT_DIM[tok])
        else:
            unresolved = True
    return units, unresolved


def _check_quantity_and_context(
    headers: tuple[str, ...],
    rows: list[tuple[str, ...]],
    field_col: int,
    target_row_idx: int,
    context_snippets: list[str],
) -> str | None:
    """Dimension-aware column classification independent of target row, plus full contextual notices."""
    field_header = headers[field_col]
    answer = rows[target_row_idx][field_col]
    if _placeholder_line(answer):
        return "placeholder_answer"

    joined_context = "\n".join(s for s in context_snippets if s)
    if _STALE_NOTICE.search(joined_context):
        return "stale_or_superseded_context"

    # Global stale check on header row + target row, PLUS table-wide global stale notices anywhere!
    if any(_STALE_NOTICE.search(h) for h in headers) or any(_STALE_NOTICE.search(c) for c in rows[target_row_idx]):
        return "stale_or_superseded_context"

    for row in rows:
        for cell_txt in row:
            if _GLOBAL_STALE_NOTICE.search(cell_txt):
                return "stale_or_superseded_context"
            if _SCALE_OR_UNIT_QUALIFIER.search(cell_txt):
                return "quantity_or_context_qualifier"

    # Classify the ENTIRE column before validating header/column unit compatibility!
    non_empty_vals = [row[field_col] for row in rows if row[field_col] and not _placeholder_line(row[field_col])]
    parsed_vals = [_QUANTITY_VAL.fullmatch(v) for v in non_empty_vals]
    any_unit_bearing = any(m and (m[2] or m[4]) for m in parsed_vals)
    any_unknown_unit = any(
        m is None and _UNKNOWN_NUM_UNIT.fullmatch(v) for m, v in zip(parsed_vals, non_empty_vals, strict=True)
    )
    all_numeric = bool(non_empty_vals) and all(m is not None for m in parsed_vals)

    # Parse ALL header denominations / unit dimensions (independent of which row is queried!)
    is_money_header = bool(_MONEY_HEADER.search(field_header))
    is_measure_header = bool(_MEASURE_HEADER.search(field_header))
    hdr_units, hdr_unresolved = _extract_header_units(field_header, all_numeric_col=all_numeric)
    if hdr_unresolved:
        return "unresolved_quantity_unit"
    if len(set(hdr_units)) > 1 or len(hdr_units) > 1:
        return "conflicting_header_units"
    hdr_unit = hdr_units[0] if hdr_units else None

    header_blob = " ".join(headers)
    has_scale_context = bool(
        _SCALE_OR_UNIT_QUALIFIER.search(joined_context) or _SCALE_OR_UNIT_QUALIFIER.search(header_blob)
    )

    # Reject unsupported unit-bearing cells (e.g., "12 lb", "12 °C", "-12 lb") in ANY quantity/measure/money column!
    if any_unknown_unit and (is_money_header or is_measure_header or hdr_unit is not None or any_unit_bearing):
        return "unresolved_quantity_unit"

    is_quantity_column = is_money_header or is_measure_header or (hdr_unit is not None) or any_unit_bearing
    if not is_quantity_column:
        if all_numeric and has_scale_context:
            return "quantity_or_context_qualifier"
        return None

    if has_scale_context:
        return "quantity_or_context_qualifier"

    if not all_numeric:
        return "heterogeneous_quantity_column"

    cell_units = [_canonical_unit(m[2], m[4]) for m in parsed_vals if m is not None]
    if any(u is not None and u[0] in {"conflict", "unknown"} for u in cell_units):
        return "heterogeneous_quantity_column"

    # Dimension compatibility between header semantics and EVERY cell in the column!
    semantic_dims = [dim for dim, pat in _SEMANTIC_HEADER_DIMS if pat.search(field_header)]
    if len(set(semantic_dims)) > 1:
        return "heterogeneous_quantity_column"
    expected_dim = semantic_dims[0] if semantic_dims else None

    if expected_dim is not None:
        if hdr_unit is not None:
            if hdr_unit[0] != expected_dim:
                return "heterogeneous_quantity_column"
            for cu in cell_units:
                if cu is not None and cu != hdr_unit:
                    return "heterogeneous_quantity_column"
            if len(set(cell_units)) > 1:
                return "heterogeneous_quantity_column"
        else:
            if any(cu is None or cu[0] != expected_dim for cu in cell_units):
                return "missing_currency_or_unit" if any(cu is None for cu in cell_units) else "heterogeneous_quantity_column"
            if len(set(cell_units)) != 1:
                return "heterogeneous_quantity_column"
    elif hdr_unit is not None:
        for cu in cell_units:
            if cu is not None and cu != hdr_unit:
                return "heterogeneous_quantity_column"
        if len(set(cell_units)) > 1:
            return "heterogeneous_quantity_column"
    else:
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

const collectOverlays = () => [...document.querySelectorAll('*')].filter(el => {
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

const hasVisibleBorderOrShadow = st => {
    if (st.boxShadow && st.boxShadow !== 'none') return true;
    for (const side of ['Top', 'Right', 'Bottom', 'Left']) {
        const w = parseFloat(st['border' + side + 'Width']) || 0;
        const style = st['border' + side + 'Style'];
        if (w > 0 && style && style !== 'none' && style !== 'hidden') {
            const [, , , a] = parseRGBA(st['border' + side + 'Color']);
            if (a >= 0.05) return true;
        }
    }
    return false;
};

const isTransparentPseudo = (node, pseudo) => {
    const ps = getComputedStyle(node, pseudo);
    const c = ps.content;
    if (c && c !== 'none' && c !== 'normal' && c !== '""' && c !== "''") {
        if (c.replace(/^["']|["']$/g, '').trim().length > 0) return false;
    }
    const [, , , bgA] = parseRGBA(ps.backgroundColor);
    if (bgA >= 0.05) return false;
    if (ps.backgroundImage && ps.backgroundImage !== 'none') return false;
    if (ps.backdropFilter && ps.backdropFilter !== 'none') return false;
    if (hasVisibleBorderOrShadow(ps)) return false;
    return true;
};

const isTransparentSameRowStretchedLink = (node, targetEl, cx, cy) => {
    if (!node || node.tagName !== 'A') return false;
    const row = targetEl.closest('tr');
    if (!row || node.closest('tr') !== row) return false;
    const st = getComputedStyle(node);
    const [, , , bgA] = parseRGBA(st.backgroundColor);
    if (bgA >= 0.05) return false;
    if (st.backgroundImage && st.backgroundImage !== 'none') return false;
    if (st.backdropFilter && st.backdropFilter !== 'none') return false;
    if (hasVisibleBorderOrShadow(st)) return false;
    if (!isTransparentPseudo(node, '::before') || !isTransparentPseudo(node, '::after')) return false;
    const w = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
    while (w.nextNode()) {
        if (!w.currentNode.data.trim()) continue;
        const rng = document.createRange();
        rng.selectNodeContents(w.currentNode);
        for (const tr of rng.getClientRects()) {
            if (cx >= tr.left && cx <= tr.right && cy >= tr.top && cy <= tr.bottom) return false;
        }
    }
    return true;
};

const clearStickyBar = target => {
    const box = target.getBoundingClientRect();
    if (box.width < 1 || box.height < 1) return;
    const cx = Math.min(Math.max(box.left + box.width / 2, 1), window.innerWidth - 2);
    const cy = Math.min(Math.max(box.top + box.height / 2, 1), window.innerHeight - 2);
    const topHit = document.elementFromPoint(cx, cy);
    if (!topHit || topHit.contains(target) || target.contains(topHit)) return;
    let bar = topHit;
    let fixedBar = null;
    while (bar && bar.nodeType === 1 && bar !== document.documentElement) {
        const bst = getComputedStyle(bar);
        if (bst.position === 'fixed' || bst.position === 'sticky') {
            const role = (bar.getAttribute('role') || '').toLowerCase();
            if (bar.tagName === 'DIALOG' || role === 'dialog' ||
                (bar.getAttribute('aria-modal') || '').toLowerCase() === 'true') {
                return;
            }
            fixedBar = bar;
            break;
        }
        bar = bar.parentElement;
    }
    if (!fixedBar) return;
    const fb = fixedBar.getBoundingClientRect();
    if (fb.top <= 4 && fb.bottom > 0 && fb.bottom < window.innerHeight * 0.4) {
        window.scrollBy(0, -(fb.bottom - box.top + 16));
    } else if (fb.bottom >= window.innerHeight - 4 && fb.top > window.innerHeight * 0.6) {
        window.scrollBy(0, (box.bottom - fb.top + 16));
    }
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
    clearStickyBar(el);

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
        // Walk ALL intervening ancestors between tnode.parentElement and el for opacity & unsupported CSS!
        let nodeCumOpacity = cumOpacity;
        let icur = parent;
        while (icur && icur.nodeType === 1 && icur !== el) {
            if (icur.hasAttribute('hidden') || icur.hasAttribute('inert') ||
                (icur.getAttribute('aria-hidden') || '').toLowerCase() === 'true') {
                return {ok: false, reason: 'hidden_or_occluded'};
            }
            const ist = getComputedStyle(icur);
            nodeCumOpacity *= parseFloat(ist.opacity);
            if (ist.display === 'none' || ist.visibility === 'hidden' || ist.visibility === 'collapse' ||
                nodeCumOpacity < 0.25 || ist.contentVisibility === 'hidden') {
                return {ok: false, reason: 'hidden_or_occluded'};
            }
            if (ist.textDecorationLine && ist.textDecorationLine.includes('line-through')) {
                return {ok: false, reason: 'pseudo_content_or_formatting'};
            }
            if ((ist.clipPath && ist.clipPath !== 'none') || (ist.filter && ist.filter !== 'none') ||
                (ist.maskImage && ist.maskImage !== 'none') || (ist.webkitMaskImage && ist.webkitMaskImage !== 'none') ||
                (ist.transform && ist.transform !== 'none') || (ist.mixBlendMode && ist.mixBlendMode !== 'normal') ||
                (ist.writingMode && ist.writingMode !== 'horizontal-tb') || (ist.direction && ist.direction !== 'ltr')) {
                return {ok: false, reason: 'hidden_or_occluded'};
            }
            icur = icur.parentElement;
        }
        const st = getComputedStyle(parent);
        if (!parent.checkVisibility({opacityProperty: true, visibilityProperty: true, contentVisibilityAuto: true})) {
            return {ok: false, reason: 'hidden_or_occluded'};
        }
        if (parseFloat(st.fontSize) < 6) return {ok: false, reason: 'hidden_or_occluded'};
        if (st.textDecorationLine && st.textDecorationLine.includes('line-through')) {
            return {ok: false, reason: 'pseudo_content_or_formatting'};
        }
        const [tr, tg, tb, ta] = parseRGBA(st.color);
        const effA = ta * nodeCumOpacity;
        const bg = effectiveBg(parent);
        // Composite text color over effective background with FULL cumulative alpha, then check WCAG luminance contrast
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
                const stack = document.elementsFromPoint(cx, cy);
                let reachedParent = false;
                for (const hit of stack) {
                    if (hit.contains(parent) || parent.contains(hit)) {
                        reachedParent = true;
                        break;
                    }
                    if (isTransparentSameRowStretchedLink(hit, el, cx, cy)) {
                        continue;
                    }
                    return {ok: false, reason: 'hidden_or_occluded'};
                }
                if (!reachedParent) {
                    return {ok: false, reason: 'hidden_or_occluded'};
                }
                for (const ov of overlays) {
                    if (el.contains(ov) || ov.contains(el)) continue;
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

const verifyOlMarkerPresentation = li => {
    let cur = li;
    let cumOp = 1.0;
    while (cur && cur.nodeType === 1) {
        const st = getComputedStyle(cur);
        cumOp *= parseFloat(st.opacity);
        if (st.display === 'none' || st.visibility === 'hidden' || cumOp < 0.25) {
            return {ok: false, reason: 'hidden_or_occluded'};
        }
        if ((st.transform && st.transform !== 'none') || (st.direction && st.direction !== 'ltr')) {
            return {ok: false, reason: 'hidden_or_occluded'};
        }
        cur = cur.parentElement;
    }
    const st = getComputedStyle(li);
    const mst = getComputedStyle(li, '::marker');
    const markerFs = parseFloat(mst.fontSize) || parseFloat(st.fontSize);
    if (markerFs < 6) return {ok: false, reason: 'hidden_or_occluded'};
    const markerContent = mst.content;
    if (markerContent === 'none' || markerContent === '""' || markerContent === "''") {
        return {ok: false, reason: 'hidden_or_occluded'};
    }
    const [tr, tg, tb, ta] = parseRGBA(mst.color || st.color);
    const effA = ta * cumOp;
    const bg = effectiveBg(li);
    const comp = [tr * effA + bg[0] * (1 - effA), tg * effA + bg[1] * (1 - effA), tb * effA + bg[2] * (1 - effA)];
    if (effA < 0.25 || contrastRatio(comp, bg) < 2.0) return {ok: false, reason: 'hidden_or_occluded'};
    return {ok: true};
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
        if (b.width <= 0 || b.height <= 0 || !el.checkVisibility({opacityProperty: true, visibilityProperty: true})) {
            return false;
        }
        if (el.tagName === 'DIALOG' || (el.getAttribute('aria-modal') || '').toLowerCase() === 'true') {
            return true;
        }
        const pos = getComputedStyle(el).position;
        return pos === 'fixed' || pos === 'absolute';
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

        // Skip structurally inert zero-cell <tr></tr> rows FIRST so leading empty rows can NEVER push
        // a competing table's headers outside the header-band scan!
        const nonEmptyRows = [];
        for (let idx = 0; idx < directRows.length; idx++) {
            const row = directRows[idx];
            const cells = [...row.children].filter(c => c.tagName === 'TH' || c.tagName === 'TD');
            if (cells.length === 0 && !squash(row.innerText)) continue;
            nonEmptyRows.push({physIdx: idx, row, cells});
        }
        if (nonEmptyRows.length < 2) continue;

        // BROAD COMPETITOR DETECTION FIRST: inspect ALL thead rows AND first 5 non-empty direct rows
        // (both <th> and <td>!), checking union-of-header-band labels so split/late/<td> competitors
        // NEVER silently disappear!
        const headerBand = [];
        for (const r of table.querySelectorAll(':scope > thead > tr')) headerBand.push(r);
        for (const entry of nonEmptyRows.slice(0, 5)) {
            if (!headerBand.includes(entry.row)) headerBand.push(entry.row);
        }
        const bandUnion = new Set();
        for (const r of headerBand) {
            for (const c of r.children) {
                if (c.tagName === 'TH' || c.tagName === 'TD') {
                    const lbl = squash(c.innerText).toLowerCase();
                    if (lbl) bandUnion.add(lbl);
                }
            }
        }
        const isSchemaCompetitor = bandUnion.has(wantKeyLow) && bandUnion.has(wantFieldLow);
        if (!isSchemaCompetitor) continue;

        // Now apply STRICT eligibility checks to this confirmed schema competitor.
        // Separate semantic header (original visible text) from displayed header (rendered innerText)
        // ONLY when a uniform computed ASCII CSS text-transform ('uppercase' or 'lowercase') explains
        // the entire difference with zero hidden contributing text nodes.
        const resolveHeaderCell = (cell) => {
            const disp = squash(cell.innerText);
            if (!disp) return {semantic: null, displayed: disp};
            const skipTags = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE']);
            const walker = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT);
            const parts = [];
            const transforms = new Set();
            while (walker.nextNode()) {
                const node = walker.currentNode;
                const raw = node.data || '';
                if (!raw.trim()) continue;
                const el = node.parentElement;
                if (!el) return {semantic: null, displayed: disp};
                let p = el, ignored = false;
                while (p && p !== cell) {
                    if (skipTags.has(p.tagName)) { ignored = true; break; }
                    p = p.parentElement;
                }
                if (ignored) continue;
                const st = getComputedStyle(el);
                const vis = el.checkVisibility({opacityProperty: true, visibilityProperty: true}) &&
                            !el.closest('[hidden],[inert],[aria-hidden=true]') &&
                            st.display !== 'none' && st.visibility !== 'hidden' &&
                            parseFloat(st.opacity) >= 0.25;
                if (!vis) {
                    // Hidden contributing text inside header cell is rejected conservatively.
                    return {semantic: null, displayed: disp};
                }
                parts.push(raw);
                transforms.add((st.textTransform || 'none').toLowerCase());
            }
            const rawVis = squash(parts.join(''));
            if (rawVis === disp) {
                return {semantic: disp, displayed: disp};
            }
            if (transforms.size === 1 && /^[\x20-\x7e]+$/.test(rawVis)) {
                const tf = [...transforms][0];
                if (tf === 'uppercase' && rawVis.toUpperCase() === disp) {
                    return {semantic: rawVis, displayed: disp};
                }
                if (tf === 'lowercase' && rawVis.toLowerCase() === disp) {
                    return {semantic: rawVis, displayed: disp};
                }
            }
            return {semantic: disp, displayed: disp};
        };

        const headerEntry = nonEmptyRows[0];
        const headerCells = headerEntry.cells;
        const allTh = headerCells.length > 0 && headerCells.every(c => c.tagName === 'TH');
        const resolvedHeaders = headerCells.map(resolveHeaderCell);
        const badHeaderText = resolvedHeaders.some(r => r.semantic === null || !r.displayed);
        const headers = resolvedHeaders.map(r => r.semantic || '');
        const displayedHeaders = resolvedHeaders.map(r => r.displayed || '');
        const lowerHeaders = headers.map(h => h.toLowerCase());
        const lowerDisplayed = displayedHeaders.map(h => h.toLowerCase());
        const exactKeyIdx = headers.indexOf(keyLabel);
        const exactFieldIdx = headers.indexOf(fieldLabel);

        const hasExact = allTh && !badHeaderText && exactKeyIdx !== -1 && exactFieldIdx !== -1;
        const dupHeaders = (
            new Set(lowerHeaders).size !== lowerHeaders.length ||
            new Set(lowerDisplayed).size !== lowerDisplayed.length
        );
        const hasNested = !!table.querySelector('table');
        const hasTfoot = !!table.querySelector('tfoot tr');
        const hasComplexHeaderAttr = !!table.querySelector('[headers], th[scope]:not([scope=col i])');
        const multipleThead = table.querySelectorAll(':scope > thead').length > 1;
        const nonEmptyTheadRows = [...table.querySelectorAll(':scope > thead > tr')].filter(
            r => [...r.children].some(c => c.tagName === 'TH' || c.tagName === 'TD') || squash(r.innerText)
        );
        const extraTheadRows = nonEmptyTheadRows.length > 1;
        const hasShadow = [...table.querySelectorAll('*')].some(el => !!el.shadowRoot);

        let malformed = (!hasExact || dupHeaders || hasNested || hasTfoot || hasShadow ||
                         hasComplexHeaderAttr || multipleThead || extraTheadRows ||
                         headers.length > 64 || nonEmptyRows.length - 1 > 5000 ||
                         headerCells.some(c => c.colSpan !== 1 || c.rowSpan !== 1));

        const parsedRows = [];
        const hiddenKeyMatches = [];
        const visibleKeyMatches = [];

        if (!malformed) {
            for (let dataIdx = 0; dataIdx < nonEmptyRows.length - 1; dataIdx++) {
                const {physIdx, row, cells} = nonEmptyRows[dataIdx + 1];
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
                parsedRows.push({dataIdx, physIdx, texts, rowVis});
                if (texts[exactKeyIdx] === keyValue) {
                    if (rowVis) visibleKeyMatches.push({dataIdx, physIdx});
                    else hiddenKeyMatches.push({dataIdx, physIdx});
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
                tIdx, headerPhysIdx: headerEntry.physIdx, headers, displayedHeaders, keyCol: exactKeyIdx, fieldCol: exactFieldIdx,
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

    const targetMatch = winner.visibleKeyMatches[0];
    const targetDataIdx = targetMatch.dataIdx;
    const targetPhysIdx = targetMatch.physIdx;
    const table = allTables[winner.tIdx];

    // Expanded wrapper-aware context collection: title, caption, aria-describedby,
    // section headings, preceding/following siblings on BOTH table AND tight wrapper containers,
    // and visible alert/warning banners!
    const contextSnippets = [];
    const seenSnippets = new Set();
    const pushCtx = raw => {
        const t = squash(raw).slice(0, 3000);
        if (t && !seenSnippets.has(t)) { seenSnippets.add(t); contextSnippets.push(t); }
    };
    if (document.title) pushCtx(document.title);
    const cap = table.querySelector(':scope > caption');
    if (cap) pushCtx(cap.innerText);
    const descId = table.getAttribute('aria-describedby');
    if (descId) {
        for (const id of descId.split(/\s+/)) {
            const el = document.getElementById(id);
            if (el) pushCtx(el.innerText);
        }
    }
    const section = table.closest('section, article, main');
    if (section) {
        for (const h of section.querySelectorAll(':scope > h1, :scope > h2, :scope > h3')) {
            pushCtx(h.innerText.slice(0, 600));
        }
    }
    const noteSel = 'h1,h2,h3,h4,h5,h6,p,div.note,div.warning,aside,footer,small,figcaption,[role=note],[role=alert]';
    const anchors = [table];
    let wrap = table.parentElement;
    for (let depth = 0; depth < 2 && wrap && wrap !== document.body; depth++, wrap = wrap.parentElement) {
        if (['DIV', 'FIGURE'].includes(wrap.tagName) && wrap.querySelectorAll('table').length === 1) {
            anchors.push(wrap);
        } else {
            break;
        }
    }
    for (const anchor of anchors) {
        let prev = anchor.previousElementSibling;
        for (let step = 0; step < 4 && prev; step++, prev = prev.previousElementSibling) {
            if (prev.matches(noteSel)) pushCtx(prev.innerText);
        }
        let nxt = anchor.nextElementSibling;
        for (let step = 0; step < 4 && nxt; step++, nxt = nxt.nextElementSibling) {
            if (nxt.matches(noteSel)) pushCtx(nxt.innerText);
        }
    }
    for (const banner of document.querySelectorAll('[role=alert], .deprecated, .obsolete, .warning, .admonition.warning')) {
        const b = banner.getBoundingClientRect();
        if (b.width > 0 && b.height > 0 && banner.checkVisibility({opacityProperty: true, visibilityProperty: true})) {
            pushCtx(banner.innerText);
        }
    }

    return {
        ok: true,
        candidate_tables: allTables.length,
        matching_tables: 1,
        tableIndex: winner.tIdx,
        headerPhysIdx: winner.headerPhysIdx,
        headers: winner.headers,
        displayedHeaders: winner.displayedHeaders,
        keyCol: winner.keyCol,
        fieldCol: winner.fieldCol,
        rowIndex: targetDataIdx,
        physicalRowIndex: targetPhysIdx,
        rows: winner.rows,
        contextSnippets,
    };
}"""


_VERIFY_TABLE_VISIBILITY_JS = (
    "([tableIndex, headerPhysIdx, keyCol, fieldCol, physRowIndex]) => {\n"
    + _VISIBILITY_LIB_JS
    + r"""
    const table = document.querySelectorAll('table')[tableIndex];
    if (!table) return {ok: false, reason: 'table_disappeared'};
    const directRows = [...table.querySelectorAll('tr')].filter(r => r.closest('table') === table);
    const headerRow = directRows[headerPhysIdx];
    const targetRow = directRows[physRowIndex];
    if (!headerRow || !targetRow) return {ok: false, reason: 'row_disappeared'};

    const keyTh = headerRow.children[keyCol];
    const fieldTh = headerRow.children[fieldCol];
    const keyTd = targetRow.children[keyCol];
    const fieldTd = targetRow.children[fieldCol];
    if (!keyTh || !fieldTh || !keyTd || !fieldTd) return {ok: false, reason: 'cell_disappeared'};

    // Measure relative geometry ATOMICALLY at a single scroll state (works for both window scrolling
    // AND nested overflow:auto scroll containers — never mixing scroll states!).
    const hrRect = headerRow.getBoundingClientRect();
    const trRect = targetRow.getBoundingClientRect();
    const kthRect = keyTh.getBoundingClientRect();
    const fthRect = fieldTh.getBoundingClientRect();
    const ktdRect = keyTd.getBoundingClientRect();
    const ftdRect = fieldTd.getBoundingClientRect();

    const aligned = (a, b) => {
        const ca = (a.left + a.right) / 2;
        const cb = (b.left + b.right) / 2;
        return (cb >= a.left - 2 && cb <= a.right + 2) || (ca >= b.left - 2 && ca <= b.right + 2);
    };
    if (!aligned(kthRect, ktdRect) || !aligned(fthRect, ftdRect) ||
        trRect.top < hrRect.bottom - 2 || trRect.top < hrRect.top) {
        return {ok: false, reason: 'visual_order_mismatch'};
    }
    const geomSig = [
        Math.round(trRect.top - hrRect.bottom),
        Math.round(ktdRect.left - kthRect.left),
        Math.round(ftdRect.left - fthRect.left),
        Math.round(ftdRect.width),
        Math.round(ftdRect.height),
    ];

    const overlays = collectOverlays();
    const rKeyTh = verifyRenderedElement(keyTh, overlays);
    if (!rKeyTh.ok) return rKeyTh;
    const rFieldTh = verifyRenderedElement(fieldTh, overlays);
    if (!rFieldTh.ok) return rFieldTh;
    const rKeyTd = verifyRenderedElement(keyTd, overlays);
    if (!rKeyTd.ok) return rKeyTd;
    const rFieldTd = verifyRenderedElement(fieldTd, overlays);
    if (!rFieldTd.ok) return rFieldTd;

    return {
        ok: true,
        keyThText: rKeyTh.text,
        fieldThText: rFieldTh.text,
        keyTdText: rKeyTd.text,
        fieldTdText: rFieldTd.text,
        geomSig,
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
        if (b.width <= 0 || b.height <= 0 || !el.checkVisibility({opacityProperty: true, visibilityProperty: true})) {
            return false;
        }
        if (el.tagName === 'DIALOG' || (el.getAttribute('aria-modal') || '').toLowerCase() === 'true') {
            return true;
        }
        const pos = getComputedStyle(el).position;
        return pos === 'fixed' || pos === 'absolute';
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
            const allRowChildren = [...row.children];
            const visCells = [];
            for (let cIdx = 0; cIdx < allRowChildren.length; cIdx++) {
                const c = allRowChildren[cIdx];
                if ((c.tagName === 'TD' || c.tagName === 'TH') && isVisBasic(c)) {
                    visCells.push({cIdx, el: c});
                }
            }
            if (visCells.length < 2) continue;
            const ord = explicitRankOrdinal(visCells[0].el.innerText);
            if (ord === null) continue;
            // Reject multi-column inventory/data rows (more than 1 distinct non-empty content cell after rank)
            const contentCells = visCells.slice(1).filter(x => squash(x.el.innerText).length > 0);
            if (contentCells.length !== 1) continue;
            items.push({
                container: row, rankEl: visCells[0].el, rankCellIdx: visCells[0].cIdx,
                ord, observedOrdinal: squash(visCells[0].el.innerText),
                contentCell: contentCells[0].el, contentCellIdx: contentCells[0].cIdx,
                itemIndex: rIdx, tableIndex: tIdx,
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

    // Evaluate ALL competing series (even >= 2 items or series not containing rankNum!)
    const validMatches = [];
    let otherSeries = 0;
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
        } else {
            otherSeries++;
        }
    }

    if (validMatches.length === 0) {
        return {ok: false, reason: invalidCompetitors ? 'unsupported_ranked_numbering' : 'no_matching_ranked_item'};
    }
    if (validMatches.length > 1 || invalidCompetitors > 0 || otherSeries > 0) {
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
    const overlays = collectOverlays();

    // Run the EXACT SAME strict shared rendered-visibility check on BOTH rankEl and titleEl!
    const visTitle = verifyRenderedElement(titleEl, overlays, {forbidDesc: true});
    if (!visTitle.ok) return visTitle;
    if (series.kind === 'ranked_rows') {
        const visRank = verifyRenderedElement(item.rankEl, overlays, {forbidDesc: true});
        if (!visRank.ok) return visRank;
    } else {
        const visMarker = verifyOlMarkerPresentation(item.rankEl);
        if (!visMarker.ok) return visMarker;
    }

    // Return deterministic structural locator indices (NO window globals for page JS to tamper with!)
    if (series.items.length > 500) return {ok: false, reason: 'series_too_large'};
    const allLinksInCell = [...item.contentCell.querySelectorAll('a[href], h1, h2, h3, h4, h5, h6')];
    const titleSelectorIdx = allLinksInCell.indexOf(titleEl);
    if (titleSelectorIdx < 0) return {ok: false, reason: 'ambiguous_ranked_title'};
    const seriesItems = series.items.map(it => `${it.observedOrdinal}:${squash(it.contentCell.innerText)}`);
    const tRect = visTitle.rect;
    const rRect = item.rankEl.getBoundingClientRect();
    const cRect = item.container.getBoundingClientRect();
    const geomSig = [
        Math.round(tRect.left - rRect.left),
        Math.round(tRect.top - rRect.top),
        Math.round(tRect.width),
        Math.round(tRect.height),
        Math.round(cRect.width),
        Math.round(cRect.height),
    ];

    return {
        ok: true,
        seriesKind: series.kind,
        seriesLength: series.items.length,
        rootIndex: series.rootIndex,
        itemIndex: item.itemIndex,
        rankCellIdx: item.rankCellIdx === undefined ? -1 : item.rankCellIdx,
        contentCellIdx: item.contentCellIdx === undefined ? -1 : item.contentCellIdx,
        titleSelectorIdx,
        observedOrdinal: item.observedOrdinal,
        titleText: visTitle.text,
        seriesItems,
        geomSig,
        url: location.href,
    };
}"""
)


def _verify_cdp_ax_table(tab, t_idx: int, header_phys_idx: int, phys_row_idx: int, key_col: int, field_col: int,
                         key_th_txt: str, field_th_txt: str, key_td_txt: str, field_td_txt: str) -> tuple[bool, tuple[int, ...], str]:
    """Bind exact live table DOM elements to Chromium's AX tree via backendDOMNodeId + loaderId."""
    node_expr = (
        f"(() => {{ const t = document.querySelectorAll('table')[{t_idx}]; "
        f"const rs = [...t.querySelectorAll('tr')].filter(r => r.closest('table') === t); "
        f"const hr = rs[{header_phys_idx}], tr = rs[{phys_row_idx}]; "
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
                          rank_cell_idx: int, content_cell_idx: int,
                          title_sel_idx: int, observed_ordinal: str, clean_title: str) -> tuple[bool, tuple[int, ...], str]:
    """Bind COMPLETE ranked-list ownership (root/item/rank/content/title) via CDP backendDOMNodeId + loaderId."""
    cdp = tab.context.new_cdp_session(tab)
    obj_id = None
    try:
        frame_info = cdp.send("Page.getFrameTree")
        loader_id = str(frame_info.get("frameTree", {}).get("frame", {}).get("loaderId", ""))
        cdp.send("DOM.getDocument", {"depth": 0})
        if series_kind == "ol_list":
            expr = (
                f"(() => {{ const ol = document.querySelectorAll('ol')[{root_idx}]; "
                f"const lis = [...ol.children].filter(c => c.tagName === 'LI'); "
                f"const li = lis[{item_idx}]; "
                f"const els = [...li.querySelectorAll('a[href], h1, h2, h3, h4, h5, h6')]; "
                f"return [ol, li, els[{title_sel_idx}]]; }})()"
            )
            expected_len = 3
        else:
            expr = (
                f"(() => {{ const t = document.querySelectorAll('table')[{root_idx}]; "
                f"const rs = [...t.querySelectorAll('tr')].filter(r => r.closest('table') === t); "
                f"const row = rs[{item_idx}]; "
                f"const rankCell = row.children[{rank_cell_idx}]; "
                f"const contentCell = row.children[{content_cell_idx}]; "
                f"const els = [...contentCell.querySelectorAll('a[href], h1, h2, h3, h4, h5, h6')]; "
                f"return [t, row, rankCell, contentCell, els[{title_sel_idx}]]; }})()"
            )
            expected_len = 5
        eval_res = cdp.send("Runtime.evaluate", {"expression": expr, "returnByValue": False})
        if "exceptionDetails" in eval_res:
            return False, (), ""
        obj_id = eval_res.get("result", {}).get("objectId")
        if not obj_id:
            return False, (), ""
        props = cdp.send("Runtime.getProperties", {"objectId": obj_id, "ownProperties": True})["result"]
        by_idx = {int(p["name"]): p["value"]["objectId"] for p in props if p["name"].isdigit() and p.get("value", {}).get("objectId")}
        if len(by_idx) != expected_len:
            return False, (), ""
        bids = tuple(cdp.send("DOM.describeNode", {"objectId": by_idx[i]})["node"]["backendNodeId"] for i in range(expected_len))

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

        title_bid = bids[2] if series_kind == "ol_list" else bids[4]
        title_ax = active_node(title_bid)
        if not title_ax or title_ax.get("role", {}).get("value") not in {"link", "heading"}:
            return False, (), ""
        if not _ax_text_clean_and_exact(title_ax, by_ax_id, clean_title):
            return False, (), ""

        if series_kind == "ol_list":
            ol_ax = active_node(bids[0])
            li_ax = active_node(bids[1])
            if not ol_ax or not li_ax:
                return False, (), ""
            if ol_ax.get("role", {}).get("value") != "list" or li_ax.get("role", {}).get("value") != "listitem":
                return False, (), ""
            if not is_desc(li_ax["nodeId"], ol_ax["nodeId"]) or not is_desc(title_ax["nodeId"], li_ax["nodeId"]):
                return False, (), ""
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
                return False, (), ""
            return True, bids, loader_id

        # ranked_rows: unconditional 5-node AX ownership proof [table, row, rankCell, contentCell, titleEl]
        def any_ax_node(bid: int) -> dict | None:
            active = active_node(bid)
            if active is not None:
                return active
            nodes = by_backend_all.get(bid, ())
            return nodes[0] if nodes else None

        table_node = any_ax_node(bids[0])
        row_node = any_ax_node(bids[1])
        rank_node = any_ax_node(bids[2])
        content_node = any_ax_node(bids[3])
        if not (table_node and row_node and rank_node and content_node):
            return False, (), ""
        if len({table_node["nodeId"], row_node["nodeId"], rank_node["nodeId"], content_node["nodeId"], title_ax["nodeId"]}) != 5:
            return False, (), ""

        rank_nodes = by_backend_all.get(bids[2], ())
        static_texts: list[str] = []
        rank_static_ids: list[str] = []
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
                    return False, (), ""
                for src in node.get("name", {}).get("sources", []):
                    if src.get("type") != "contents" and "value" in src and not src.get("superseded"):
                        return False, (), ""
                if node.get("role", {}).get("value") == "StaticText":
                    txt = squash(node.get("name", {}).get("value", ""))
                    if txt:
                        static_texts.append(txt)
                        rank_static_ids.append(node["nodeId"])
            stack.extend(node.get("childIds", []))
        if squash(" ".join(static_texts)) != observed_ordinal or not rank_static_ids:
            return False, (), ""

        # Every ownership link in the 5-node hierarchy MUST hold unconditionally.
        if not is_desc(row_node["nodeId"], table_node["nodeId"]):
            return False, (), ""
        if not is_desc(rank_node["nodeId"], row_node["nodeId"]):
            return False, (), ""
        if not is_desc(content_node["nodeId"], row_node["nodeId"]):
            return False, (), ""
        if not is_desc(title_ax["nodeId"], content_node["nodeId"]):
            return False, (), ""
        if is_desc(title_ax["nodeId"], rank_node["nodeId"]):
            return False, (), ""
        if not all(is_desc(sid, rank_node["nodeId"]) for sid in rank_static_ids):
            return False, (), ""
        return True, bids, loader_id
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


def _fetch_ax_subgraph(
    cdp,
    backend_ids: tuple[int, ...],
    expand_ids: tuple[int, ...] = (),
) -> tuple[dict[int, dict], dict[str, dict]]:
    """Fetch exact AX nodes, ancestor chains, and complete cell subtrees via scoped CDP calls.

    Avoids full-document `Accessibility.getFullAXTree` stalls (>15s on 1-2 MB manuals) while
    preserving 100% identical role, name, description, ancestor-ownership, and descendant checks.
    """
    by_backend: dict[int, dict] = {}
    by_ax_id: dict[str, dict] = {}
    cdp.send("Accessibility.enable")

    def ingest(nodes: list[dict]) -> None:
        for node in nodes:
            nid = node.get("nodeId")
            if nid is not None:
                by_ax_id[nid] = node
            bid = node.get("backendDOMNodeId")
            if bid is not None and not node.get("ignored"):
                by_backend[bid] = node

    for bid in backend_ids:
        part = cdp.send("Accessibility.getPartialAXTree", {"backendNodeId": bid, "fetchRelatives": True})
        ingest(part.get("nodes", []))

    # Expand all descendants ONLY for text-verified target cells so `_ax_text_clean_and_exact` sees EVERY child.
    expanded: set[str] = set()
    queue: list[tuple[str, int]] = [
        (by_backend[bid]["nodeId"], 0) for bid in expand_ids if bid in by_backend
    ]
    while queue:
        nid, depth = queue.pop()
        if nid in expanded or depth > 16:
            continue
        expanded.add(nid)
        node = by_ax_id.get(nid)
        if not node:
            continue
        child_ids = node.get("childIds", [])
        if any(cid not in by_ax_id for cid in child_ids):
            sub = cdp.send("Accessibility.getChildAXNodes", {"id": nid})
            ingest(sub.get("nodes", []))
        for cid in child_ids:
            if cid in by_ax_id:
                queue.append((cid, depth + 1))
    return by_backend, by_ax_id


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
    seen_ids: set[str] = set()
    stack = list(ax.get("childIds", []))
    while stack:
        cid = stack.pop()
        if cid in seen_ids:
            continue
        seen_ids.add(cid)
        child = by_ax_id.get(cid)
        if not child:
            # Fail closed if any descendant AX node could not be materialized.
            return False
        # Always traverse descendants even through ignored wrapper nodes!
        stack.extend(child.get("childIds", []))
        if child.get("ignored"):
            continue
        if child.get("description", {}).get("value"):
            return False
        for src in child.get("name", {}).get("sources", []):
            if src.get("type") != "contents" and "value" in src and not src.get("superseded"):
                return False
    return True


def _verify_cdp_ax_common(tab, js_node_array_expr: str,
                          expected_specs: list[tuple[set[str], str | None]],
                          *, verify_table_ownership: bool) -> tuple[bool, tuple[int, ...], str]:
    cdp = tab.context.new_cdp_session(tab)
    obj_id = None
    try:
        frame_info = cdp.send("Page.getFrameTree")
        loader_id = str(frame_info.get("frameTree", {}).get("frame", {}).get("loaderId", ""))
        cdp.send("DOM.getDocument", {"depth": 0})
        eval_res = cdp.send("Runtime.evaluate", {"expression": js_node_array_expr, "returnByValue": False})
        if "exceptionDetails" in eval_res:
            return False, (), ""
        obj_id = eval_res.get("result", {}).get("objectId")
        if not obj_id:
            return False, (), ""
        props = cdp.send("Runtime.getProperties", {"objectId": obj_id, "ownProperties": True})["result"]
        by_index = {
            int(p["name"]): p["value"]["objectId"]
            for p in props
            if p["name"].isdigit() and p.get("value", {}).get("objectId")
        }
        if len(by_index) != len(expected_specs):
            return False, (), ""
        backend_ids = tuple(
            cdp.send("DOM.describeNode", {"objectId": by_index[idx]})["node"]["backendNodeId"]
            for idx in range(len(expected_specs))
        )
        expand_ids = tuple(
            bid for bid, (_roles, txt) in zip(backend_ids, expected_specs, strict=True) if txt is not None
        )
        by_backend, by_ax_id = _fetch_ax_subgraph(cdp, backend_ids, expand_ids=expand_ids)

        matched_ax: list[dict] = []
        for bid, (allowed_roles, expected_text) in zip(backend_ids, expected_specs, strict=True):
            ax = by_backend.get(bid)
            if not ax or ax.get("ignored"):
                return False, (), ""
            if ax.get("role", {}).get("value", "") not in allowed_roles:
                return False, (), ""
            if ax.get("description", {}).get("value"):
                return False, (), ""
            if any(p.get("name") == "roledescription" for p in ax.get("properties", [])):
                return False, (), ""
            if expected_text is not None and not _ax_text_clean_and_exact(ax, by_ax_id, expected_text):
                return False, (), ""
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
                return False, (), ""
            if not all(is_desc(h["nodeId"], table_id) for h in (matched_ax[2], matched_ax[3])):
                return False, (), ""
            if not all(is_desc(c["nodeId"], row_id) for c in (matched_ax[4], matched_ax[5])):
                return False, (), ""
        return True, backend_ids, loader_id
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
    """Run one complete, self-contained table verification pass + return full evidence identity tuple."""
    disc = tab.evaluate(_DISCOVER_TABLE_JS, [query.key, query.field, query.value])
    cand_tables = int(disc.get("candidate_tables", 0))
    match_tables = int(disc.get("matching_tables", 0))
    if not disc.get("ok"):
        return None, None, str(disc.get("reason", "no_matching_table")), cand_tables, match_tables

    if route_vol == "high":
        return None, None, "high_volatility_table_route", cand_tables, match_tables

    headers = tuple(disc["headers"])
    displayed_headers = tuple(disc.get("displayedHeaders", disc["headers"]))
    if len(displayed_headers) != len(headers):
        return None, None, "invalid_header_literal", cand_tables, match_tables
    rows = [tuple(r) for r in disc["rows"]]
    key_col = int(disc["keyCol"])
    field_col = int(disc["fieldCol"])
    row_idx = int(disc["rowIndex"])
    header_phys_idx = int(disc["headerPhysIdx"])
    phys_row_idx = int(disc["physicalRowIndex"])
    t_idx = int(disc["tableIndex"])
    context_snippets = disc.get("contextSnippets", [])
    ctx_hash = hashlib.sha256("\n".join(context_snippets).encode("utf-8")).hexdigest()
    rows_hash = hashlib.sha256(
        "\n".join("\t".join(r) for r in rows).encode("utf-8")
    ).hexdigest()

    # Unified literal validation across ALL semantic & displayed headers and ALL key-column cells!
    if any(_clean_literal(h) is None or len(h) > _MAX_HEADER_CHARS for h in headers):
        return None, None, "invalid_header_literal", cand_tables, match_tables
    if any(_clean_literal(h) is None or len(h) > _MAX_HEADER_CHARS for h in displayed_headers):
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

    vis = tab.evaluate(_VERIFY_TABLE_VISIBILITY_JS, [t_idx, header_phys_idx, key_col, field_col, phys_row_idx])
    if not vis.get("ok"):
        return None, None, str(vis.get("reason", "hidden_or_occluded")), cand_tables, match_tables
    if (
        vis.get("url") != url
        or vis["keyThText"] != displayed_headers[key_col]
        or vis["fieldThText"] != displayed_headers[field_col]
        or vis["keyTdText"] != clean_key
        or vis["fieldTdText"] != clean_ans
    ):
        return None, None, "unstable_dom", cand_tables, match_tables

    ax_ok, backend_ids, loader_id = _verify_cdp_ax_table(
        tab, t_idx, header_phys_idx, phys_row_idx, key_col, field_col,
        vis["keyThText"], vis["fieldThText"], vis["keyTdText"], vis["fieldTdText"],
    )
    if not ax_ok or not loader_id:
        return None, None, "ax_mismatch", cand_tables, match_tables

    binding = TableBinding(
        url=url,
        structure="html_table",
        table_index=t_idx,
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
    geom_sig = tuple(vis.get("geomSig", ()))
    evidence_id = (
        loader_id, t_idx, header_phys_idx, phys_row_idx, len(rows),
        rows_hash, displayed_headers, backend_ids, geom_sig, ctx_hash,
    )
    return binding, evidence_id, None, cand_tables, match_tables


def _capture_ranked_snapshot(
    tab, url: str, rank_num: int, route_vol: str,
) -> tuple[RankedBinding | None, tuple[Any, ...] | None, str | None]:
    """Run one complete, self-contained ranked-list verification pass + return full evidence identity tuple."""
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
    rank_cell_idx = int(ranked.get("rankCellIdx", -1))
    content_cell_idx = int(ranked.get("contentCellIdx", -1))
    title_sel_idx = int(ranked["titleSelectorIdx"])
    ax_ok, backend_ids, loader_id = _verify_cdp_ax_ranked(
        tab,
        ranked["seriesKind"],
        root_idx,
        item_idx,
        rank_cell_idx,
        content_cell_idx,
        title_sel_idx,
        ranked["observedOrdinal"],
        clean_title,
    )
    if not ax_ok or not loader_id:
        return None, None, "ax_mismatch"

    binding = RankedBinding(
        url=url,
        structure="ranked_list",
        series_kind=ranked["seriesKind"],
        root_index=root_idx,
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
    series_digest = hashlib.sha256("\n".join(ranked.get("seriesItems", [])).encode("utf-8")).hexdigest()
    geom_sig = tuple(ranked.get("geomSig", ()))
    evidence_id = (
        loader_id, ranked["seriesKind"], root_idx, item_idx,
        rank_cell_idx, content_cell_idx, title_sel_idx,
        series_digest, backend_ids, geom_sig,
    )
    return binding, evidence_id, None


def native_lookup(
    goal: str,
    *,
    parsed_query: TableQuery | None = None,
    allowed_urls: frozenset[str] | None = None,
    timeout_s: float = 15.0,
    allow_local: bool = False,
    allow_ranked_list: bool = True,
    allow_volatile_one_shot: bool = False,
    settle_ms: int = _SETTLE_MS,
    document_observer: Callable[[dict[str, Any]], None] | None = None,
    fail_on_blocked_dynamic_loads: bool = False,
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

    if parsed_query is not None:
        if (isinstance(goal, str) and external_commit_intent(goal)) or not valid_table_query(parsed_query):
            return abstain("query_parse_failed")
        query = parsed_query
    else:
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
        ss_loaded_req_by_root: dict[int, int] = {}
        ss_finished_req_ids: set[int] = set()
        ss_failed_ids: set[int] = set()
        ss_log: list[dict[str, Any]] = []
        observer_payload: dict[str, Any] | None = None

        def root_req_id(req) -> int:
            cur = req
            while getattr(cur, "redirected_from", None) is not None:
                cur = cur.redirected_from
            return id(cur)

        def ss_counts() -> tuple[int, int, int]:
            # Only stylesheets whose FINAL HTTP 200 text/css request finished transfer count as loaded!
            completed_ok = {
                rid for rid, final_req_id in ss_loaded_req_by_root.items()
                if rid not in ss_failed_ids and final_req_id in ss_finished_req_ids
            }
            return len(ss_req_ids), len(completed_ok), len(ss_failed_ids)

        def flush_observer() -> None:
            if observer_payload is not None:
                observer_payload["stylesheets"] = list(ss_log)

        try:
            doc_redirected = False
            blocked_dynamic_loads = False

            def route_handler(route):
                nonlocal doc_redirected, blocked_dynamic_loads
                req = route.request
                rurl = req.url
                rparts = urlsplit(rurl)
                if req.method != "GET":
                    return route.abort()
                if req.resource_type == "document":
                    if rurl != url:
                        return route.abort()
                    if is_local:
                        return route.continue_()
                    try:
                        status, hdrs, body, final_u, redir = fetch_public_only(
                            rurl, allow_redirects=False, max_bytes=_MAX_DOC_BYTES,
                            timeout_s=web._left(timeout_s),
                            accept="text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
                        )
                        if redir or final_u != url:
                            doc_redirected = True
                            return route.abort()
                        return route.fulfill(status=status, headers=hdrs, body=body)
                    except Exception:
                        return route.abort()
                if req.resource_type == "stylesheet":
                    rid = root_req_id(req)
                    ss_req_ids.add(rid)
                    rhost = (rparts.hostname or "").lower()
                    if rparts.scheme in ("http", "https") and rhost:
                        if is_local:
                            if rparts[:2] == origin:
                                return route.continue_()
                        elif rparts.scheme == "https" and rparts.port in (None, 443):
                            try:
                                status, hdrs, body, _final_u, _redir = fetch_public_only(
                                    rurl, allow_redirects=True, max_redirects=3,
                                    max_bytes=2_000_000, timeout_s=web._left(timeout_s),
                                    accept="text/css,*/*;q=0.1",
                                )
                                rmime = hdrs.get("content-type", "").split(";")[0].strip().lower()
                                if status == 200 and rmime == "text/css":
                                    return route.fulfill(status=status, headers=hdrs, body=body)
                                ss_failed_ids.add(rid)
                                ss_log.append({"url": rurl, "status": status, "mime": rmime})
                                return route.abort()
                            except Exception:
                                pass
                    ss_failed_ids.add(rid)
                    ss_log.append({"url": rurl, "status": "aborted_by_policy"})
                    return route.abort()
                if req.resource_type == "script" and rparts[:2] == origin:
                    if is_local:
                        return route.continue_()
                    try:
                        status, hdrs, body, _final_u, _redir = fetch_public_only(
                            rurl, allow_redirects=True, max_redirects=2,
                            max_bytes=4_000_000, timeout_s=web._left(timeout_s),
                        )
                        if status == 200:
                            return route.fulfill(status=status, headers=hdrs, body=body)
                    except Exception:
                        pass
                    blocked_dynamic_loads = True
                    return route.abort()
                if req.resource_type in ("fetch", "xhr", "eventsource", "websocket", "script"):
                    blocked_dynamic_loads = True
                return route.abort()

            def ws_handler(ws):
                nonlocal blocked_dynamic_loads
                blocked_dynamic_loads = True
                ws.close()

            context.route("**/*", route_handler)
            context.route_web_socket("**/*", ws_handler)
            tab = context.new_page()

            def on_response(resp):
                nonlocal blocked_dynamic_loads
                req = resp.request
                if req.resource_type == "stylesheet":
                    rid = root_req_id(req)
                    ss_req_ids.add(rid)
                    rmime = resp.headers.get("content-type", "").split(";")[0].strip().lower()
                    ss_log.append({"url": resp.url, "status": resp.status, "mime": rmime})
                    if resp.status == 200 and rmime == "text/css":
                        ss_loaded_req_by_root[rid] = id(req)
                    elif resp.status >= 400 or (200 <= resp.status < 300 and rmime != "text/css"):
                        ss_failed_ids.add(rid)
                elif req.resource_type == "script" and resp.status >= 400:
                    blocked_dynamic_loads = True

            def on_finished(req):
                if req.resource_type == "stylesheet":
                    ss_finished_req_ids.add(id(req))

            def on_failed(req):
                nonlocal blocked_dynamic_loads
                if req.resource_type == "stylesheet":
                    rid = root_req_id(req)
                    ss_req_ids.add(rid)
                    if rid not in ss_failed_ids:
                        ss_failed_ids.add(rid)
                        ss_log.append({"url": req.url, "status": "request_failed"})
                elif req.resource_type in ("script", "fetch", "xhr", "eventsource", "websocket"):
                    blocked_dynamic_loads = True

            tab.on("response", on_response)
            tab.on("requestfinished", on_finished)
            tab.on("requestfailed", on_failed)

            response = tab.goto(url, wait_until="load", timeout=web._left(timeout_s) * 1000)
            # Bounded readiness wait (up to 500ms) for document.readyState === 'complete'
            for _ in range(10):
                try:
                    if tab.evaluate("() => document.readyState === 'complete'"):
                        break
                except Exception:
                    break
                tab.wait_for_timeout(50)
            ss_req, ss_loaded, ss_failed = ss_counts()
            for _ in range(10):
                if ss_failed > 0 or ss_loaded == ss_req:
                    break
                tab.wait_for_timeout(50)
                ss_req, ss_loaded, ss_failed = ss_counts()
            if fail_on_blocked_dynamic_loads and not blocked_dynamic_loads:
                tab.wait_for_timeout(50)
            if response is None:
                return abstain("fetch_or_redirect_failed", url=url, route_vol=route_vol, error_category="transport")

            final_url = tab.url
            status_code = response.status
            mime = response.headers.get("content-type", "").split(";")[0].strip().lower()
            raw_body = b""
            body_capture_failed = False
            try:
                raw_body = response.body()
            except Exception:
                body_capture_failed = True
                raw_body = b""
            observer_payload = {
                "url": url,
                "response_url": response.url,
                "final_url": final_url,
                "http_status": status_code,
                "mime": mime,
                "redirected": response.request.redirected_from is not None,
                "headers": dict(response.headers),
                "body": raw_body,
                "stylesheets": list(ss_log),
            }
            if document_observer is not None:
                document_observer(observer_payload)
            if body_capture_failed or not raw_body:
                return abstain(
                    "empty_document_capture", url=url, final_url=final_url,
                    http_status=status_code, route_vol=route_vol,
                    ss_req=ss_req, ss_loaded=ss_loaded, ss_failed=ss_failed,
                    error_category="transport",
                )
            if (doc_redirected or status_code != 200 or response.request.redirected_from is not None
                    or "refresh" in response.headers or response.url != url or final_url != url
                    or mime != "text/html"):
                return abstain(
                    "fetch_or_redirect_failed", url=url, final_url=final_url,
                    http_status=status_code, route_vol=route_vol,
                    ss_req=ss_req, ss_loaded=ss_loaded, ss_failed=ss_failed,
                    error_category="transport" if final_url.startswith("chrome-error://") else None,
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

            if _is_live_page_personalized(tab):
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
                if _is_live_page_personalized(tab):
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
                    url=snap2.url, structure=snap2.structure, table_index=snap2.table_index,
                    headers=snap2.headers, key_column=snap2.key_column, field_column=snap2.field_column,
                    row_index=snap2.row_index, key_label=snap2.key_label,
                    key_value=snap2.key_value, field_label=snap2.field_label,
                    answer=snap2.answer, route_volatility=route_vol, reusable=True,
                    ax_verified=True, visibility_verified=True, stability_verified=True,
                    captured_at=time.time(),
                )
                flush_observer()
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
                if _is_live_page_personalized(tab):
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
                    root_index=r2.root_index, series_length=r2.series_length,
                    observed_ordinal=r2.observed_ordinal, item_index=r2.item_index, answer=r2.answer,
                    route_volatility=route_vol, reusable=False,
                    ax_verified=True, visibility_verified=True, stability_verified=True,
                    captured_at=time.time(),
                )
                flush_observer()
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

            final_reason = err1 or "no_matching_table"
            if (
                fail_on_blocked_dynamic_loads
                and blocked_dynamic_loads
                and final_reason in ("no_tables_on_page", "no_matching_table")
            ):
                final_reason = "dynamic_load_blocked"
            return abstain(
                final_reason,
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
            flush_observer()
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
