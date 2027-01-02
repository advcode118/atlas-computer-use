"""Browser actions for Compass: do things on a site, check every step, and do them again without a model.

A run is a list of steps. Each step records the page it started on (``before``), what it touched (``target``: role,
accessible name, nearby text and a few selectors), what it typed or chose (``value``, maybe a ``{param}``) and what
the page showed afterwards (``after``: the new address, or lines that appeared). That makes every step an edge from
one page state to the next, so routes that pass through the same page can later be joined into a graph.

First visit: a model looks at the page (a numbered list of what can be clicked or typed in, plus the visible text)
and answers with a few steps at a time. Every step is run and recorded. The run ends only when text copied from the
live page proves the task is done.

Repeat: the saved steps run with no model. Before a step the page must be the one it was recorded on; the target
must resolve to exactly one element with the recorded role and name; afterwards the recorded change must show up.
These checks are cheap (one script per check, polled every 100 ms) and tolerant of what legitimately varies
(numbers inside lines, which of several appeared lines shows up). When a check fails the model takes over from the
page as it is now, and the route is saved again with the repaired tail.

Safety: anything a step sends (a form POST, a fetch that writes) is refused unless the caller approved sends. A
run that has sent something is never restarted from scratch, so nothing is done twice. Password values are never
stored, and are blanked in traces.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import re
import secrets
import shutil
import tempfile
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Collection
from urllib.parse import parse_qsl, quote, quote_plus, unquote, unquote_plus, urlsplit, urlunsplit

from compass.approvals import ApprovalError, ApprovalToken, attachment_metadata, capture_commit_preview
from compass.fields import DATE_FORMS, NUMBER_FORMS, PART_FORMS, SPAN_FORMS, TIME_FORMS, _month, as_field, counted, date_gaps, forms_of, period_gap, lists_months, same_month, span, when
from compass.files import MOST_BYTES, file_text, free_path
from compass import several
from compass.guards import ACTIVE_JS, DEEP_JS, DOES_FOR_YOU, PURPOSE_JS, STAKES_JS, commits, commits_request, grave_question, named_commit, purpose
from compass.visual import VisualError, VisualLease, click_at_with_lease, parse_xy
from atlas.compass.pageweb import (_ACTS, _ADVERTS, _SEARCHY, _STATISTICS, BrowserSession, _also_acts, NeedsApproval, PageError, Web, _loading, _other_site,
                                   registrable, squash)

YES_S = 10.0  # how long after a step that was said yes to its late requests still go, while nothing else is done
ACT_VERBS = ("click", "fill", "choose", "check", "uncheck", "press", "goto")
STILL_S = 0.25  # a page that has not changed for this long is worth a question to the model, while it is watched on
ALL_VERBS = (*ACT_VERBS, "hover", "scroll", "back", "switch_tab", "close_tab", "upload", "drag", "wait", "click_at", "double_click", "right_click", "keep", "peek")
MAX_ELEMENTS = 160
TEXT_CHARS = 5000
MORE_CHARS = 2500  # of a longer page: the lines further down that speak of the task, and what a scroll brought on the screen
READ_ON_CHARS = 5000  # what each further scroll shows of a page, or of a file, that is longer than that
# Where a link leads within its own page: the first words there, and the how-manieth place that says them.
SECTION_JS = r"""e => { const d = e.ownerDocument, l = d.location, a = e === d.documentElement ? l : e.closest('a[href*="#"]'); if (!a) return null; const u = new URL(a.href, d.baseURI);
  if (u.hash.length < 2 || u.origin + u.pathname + u.search !== l.origin + l.pathname + l.search) return null;
  const id = decodeURIComponent(u.hash.slice(1)), t = d.getElementById(id) || d.getElementsByName(id)[0]; if (!t) return null;
  const w = d.createTreeWalker(d.body, NodeFilter.SHOW_TEXT), seen = n => { const p = n.parentElement; return p && p.getClientRects().length && getComputedStyle(p).visibility !== 'hidden'; };
  w.currentNode = t; let n, s = '', nth = 1;
  while (!s && (n = w.nextNode())) if (seen(n)) s = n.data.split('\n').map(x => x.trim()).find(x => x.length > 3) || '';
  if (!s) return null; s = s.slice(0, 80); const at = n, low = s.toLowerCase(); w.currentNode = d.body;
  while ((n = w.nextNode()) && n !== at) { const k = n.data.toLowerCase().split(low).length - 1; if (k && seen(n)) nth += k; }
  return [s, nth]; }"""
MAX_OBSERVATION_CHARS = 24_000  # hard prompt-size ceiling: prevents 300k-token blowups on pathological pages
DOWNLOAD_S = 30.0  # how long a step waits for a file that has begun to arrive
FILE_LINE = "File | "  # before each line of a downloaded file in the page's text
MAX_DOWNLOAD_PREVIEW_CHARS = 1_200
PAGE_CHARS = 200_000
STEP_POST_WAIT_S = 6.0
STEP_PRE_WAIT_S = 3.0
REST_MS = 350  # a number that a script wrote is what it will be after this long: the last one before the end stands for up to 0.3 s
CALL_S = 15.0  # how long one look at a page, or one wait, may take before the page counts as frozen
ACT_S = 30.0  # and one click, or one new address
_CHALLENGE = re.compile(r"(?:verif(?:y|ies|ying)|confirm|prove|check|sure)(?: that)? you(?:'|\u2019| a)re (?:a )?(?:human|not a (?:ro)?bot)|are you a (?:person or a )?robot|captcha|human challenge requires|complete the verification|press (?:&|and) hold|"
                        r"checking your browser|security verification|just a moment", re.I)

# ---- page scripts ------------------------------------------------------------------------------------------------

_PRELUDE = DEEP_JS + r"""
const INTERACTIVE = 'a[href],button,input:not([type=hidden]),select,textarea,summary,[role=button],[role=link],' +
  '[role=checkbox],[role=radio],[role=tab],[role=menuitem],[role=option],[role=switch],[role=combobox],' +
  '[role=textbox],[role=searchbox],[contenteditable=""],[contenteditable=true],[onclick],[draggable=true],' +
  '[role=slider],[role=treeitem],[role=menuitemcheckbox],[role=menuitemradio],[role=gridcell][tabindex]:not(:has(button,a)),[ondblclick],[oncontextmenu]:not(body),' +
  'img[alt]:not(a *):not(button *)';  // pictures that are not links: a menu or a caption may show on hover
const norm = s => (s || '').replace(/\s+/g, ' ').trim();
const low = s => norm(s).toLowerCase();
// A drawer that is closed often stands ready beside the window (a basket, a menu, "my favourites"). No scrolling brings it in.
const FIXED = new WeakMap();
const fixedAt = e => { if (!e || e === document.documentElement) return null; if (FIXED.has(e)) return FIXED.get(e);
  const f = getComputedStyle(e).position === 'fixed' ? e : fixedAt(e.parentElement || hostOf(e)); FIXED.set(e, f); return f; };
const beside = r => r.left >= innerWidth || r.right <= 0 || r.top >= innerHeight || r.bottom <= 0;
const parked = (e, r) => { if (!beside(r)) return false; const f = fixedAt(e); if (!f) return false; const b = f === e ? r : f.getBoundingClientRect(); return b.width > 0 && b.height > 0 && beside(b); };
const vis = e => { const r = e.getBoundingClientRect(); if (r.width < 1 || r.height < 1 || (r.width <= 1 && r.height <= 1)) return false;  // 1x1: a hidden "skip to" link
  if (parked(e, r) || (e.checkVisibility && !e.checkVisibility())) return false;  // what a closed <details> holds still has a size
  const s = getComputedStyle(e); if (s.visibility === 'hidden' || s.display === 'none') return false;
  // custom-styled boxes hide the real input with opacity 0 and draw a picture instead; it still takes clicks
  return Number(s.opacity) !== 0 || (e.tagName === 'INPUT' && ['checkbox', 'radio'].includes((e.type || '').toLowerCase())); };
// Everything a person could act on, in page order. Many shops build buttons from plain <div>s with a script behind them.
// Such an element counts when it holds no control of its own and either is the outermost one to show the hand cursor, or
// carries its own click handler (Vue keeps it in _vei, React in its props, jQuery in its data).
const reactClick = e => { for (const k of Object.keys(e)) if (k.startsWith('__reactProps$')) return !!(e[k] && e[k].onClick); return false; };
const jqClick = e => { try { const q = window.jQuery; const v = q && q._data && q._data(e, 'events'); return !!(v && v.click && v.click.some(h => !h.selector)); }
  catch (err) { return false; } };
const handled = e => !!(e.onclick || (e._vei && e._vei.onClick) || reactClick(e) || jqClick(e)) && (e.innerText || '').length <= 300;
// An entry of a menu whose links have no address (Angular keeps the handler to itself, and the style shows no hand). Old anchors have a name or an id.
const entry = e => e.tagName === 'A' && !e.name && !e.id && e.parentElement?.tagName === 'LI' && norm(e.textContent).length <= 60 && e.parentElement.parentElement &&
  e.parentElement.parentElement.querySelectorAll(':scope > li > a:not([href]):not([name]):not([id])').length > 2;
// A consent wall often stands in a shadow root, where a plain search of the page does not look. Only what is on top counts.
const walls = () => { const out = new Set(); for (const y of [innerHeight / 2, innerHeight - 40]) {
    const t = document.elementFromPoint(innerWidth / 2, y); if (t && t.shadowRoot) out.add(t.shadowRoot); } return [...out]; };
let ROOTS = null;  // every open shadow root of the page, in page order
const roots = () => ROOTS || (ROOTS = document.body ? rootsIn(document.body) : []);
const every = sel => { const out = [...document.querySelectorAll(sel)]; for (const r of roots()) out.push(...r.querySelectorAll(sel)); return out; };
const inside = sel => { let at = [document]; const hops = sel.split(' >>> ');  // "x-card:nth-child(2) >>> p.price"
  hops.forEach((s, i) => { at = at.flatMap(r => [...r.querySelectorAll(s)]); if (i < hops.length - 1) at = at.map(e => e.shadowRoot).filter(Boolean); }); return at; };
// What a step brought up for a moment and then went ("Saved as draft 4417"), and what a copy button copied: see WATCH_JS.
const passing = () => { const seen = window.__compassSeen; if (!seen) return []; const now = low(document.body ? document.body.innerText : '');
  return [...[...seen.said].filter(([e, [t, firm]]) => !now.includes(low(t)) && (firm || !e.isConnected)).map(p => p[1][0]).slice(-3), ...(seen.copied ? ['Copied: ' + seen.copied] : [])]; };
// A small component that only says something ("4 days ago" on GitHub) is missing from the page's own text. It is put where it stands,
// after the words before it, with the full date it is short for. One whose place is not certain goes to the end, like the others.
const PLACED = new Set();
const inPlace = text => { let from = 0; PLACED.clear(); if (!roots().length) return text;
  const seen = n => { const p = n.parentElement; return /\S/.test(n.data) && p && !['SCRIPT', 'STYLE', 'NOSCRIPT'].includes(p.tagName) && !(p.shadowRoot && !n.assignedSlot) && p.getClientRects().length > 0; };
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, n => seen(n) ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_SKIP);
  const rx = (s, end) => (end ? norm(s).slice(-40) : norm(s).slice(0, 40)).trim().split(' ').map(x => x.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('\\s+');
  for (const r of roots()) { const h = r.host; if (h.getRootNode() !== document || norm(h.innerText) || !h.getClientRects().length) continue;
    let s = norm(rootText(r)); if (!s || s.length > 120 || r.querySelector(INTERACTIVE)) continue;
    w.currentNode = h; const p = w.previousNode(), q = p && w.previousNode(); let last = h; while (last.lastChild) last = last.lastChild; w.currentNode = last; const n = w.nextNode(); if (!p) continue;
    const hit = new RegExp((q ? rx(q.data, true) + '\\s*' : '') + rx(p.data, true) + (n ? '(?=\\s*' + rx(n.data, false) + ')' : ''), 'i').exec(text.slice(from)); if (!hit) continue;
    const tip = norm(h.getAttribute('title')); if (/\d{4}/.test(tip) && !/\d{4}/.test(s)) s += ' (' + tip + ')';
    const g = document.createRange(); g.selectNodeContents(p); const a = g.getBoundingClientRect(), b = h.getBoundingClientRect();
    const at = from + hit.index + hit[0].length, put = (Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 2 ? ' ' : '\n') + s;
    text = text.slice(0, at) + put + text.slice(at); from = at + put.length; PLACED.add(r); }
  return text; };
const pageText = () => { const wall = walls(); return [document.body ? inPlace(document.body.innerText) : '', ...passing(), ...roots().filter(r => !PLACED.has(r)).map(r => { const t = rootText(r);
    return wall.includes(r) && /\b(?:cookies?|consent|gdpr|your privacy)\b/i.test(t) ? '' : t; })].filter(t => t.trim()).join('\n'); };
const listed = () => { const wall = walls().flatMap(w => [...w.querySelectorAll(INTERACTIVE)]); if (!roots().length) return listedIn(document);
  const all = new Set([document, ...roots()].flatMap(listedIn)); const out = [];  // in page order, each component's own where it stands
  const walk = r => { for (const e of r.querySelectorAll('*')) { if (all.has(e)) out.push(e); if (e.shadowRoot) walk(e.shadowRoot); } };
  walk(document); const first = new Set(wall); return [...wall, ...out.filter(e => !first.has(e))]; };
const cursorOf = e => getComputedStyle(e).cursor;
const outer = (e, c) => cursorOf(e) === c && !(e.parentElement && cursorOf(e.parentElement) === c);
// An icon or a word with the help cursor: the site says that a note shows on hover. One from a title is drawn by the browser and is not in the page.
const helpNote = e => outer(e, 'help') && !e.matches(INTERACTIVE) && !handled(e) && !e.closest('[title]') && !e.querySelector('[title]');
const listedIn = root => { const found = new Set(root.querySelectorAll(INTERACTIVE));
  const plain = root.querySelectorAll('a:not([href]),div,span,li,td,p,b,strong,em,h1,h2,h3,h4,h5,figure,section,article,dfn');
  if (plain.length > 6000) return [...found];
  const extra = new Set();
  for (const e of plain) { if (found.has(e)) continue; const note = helpNote(e);
    if (!(note || handled(e) || entry(e) || outer(e, 'pointer'))) continue;
    if (e.closest(INTERACTIVE) || e.closest('label') || [...e.querySelectorAll(INTERACTIVE)].some(vis)) continue;  // a closed list holds its options, hidden
    if (note || norm(e.innerText) || e.getAttribute('aria-label') || e.getAttribute('title') || (root !== document && norm(slotText(e)))) extra.add(e); }
  for (const e of [...extra]) if ([...extra].some(x => x !== e && e.contains(x))) extra.delete(e);  // the inner one is the button
  return extra.size ? [...root.querySelectorAll('*')].filter(e => found.has(e) || extra.has(e)) : [...found]; };
const roleOf = e => { const r = e.getAttribute('role'); if (r) return r.toLowerCase(); const t = e.tagName.toLowerCase();
  if (t === 'a') return 'link'; if (t === 'button' || t === 'summary') return 'button'; if (t === 'select') return 'combobox';
  if (t === 'textarea') return 'textbox';
  if (t === 'input') { const ty = (e.getAttribute('type') || 'text').toLowerCase();
    if (['button', 'submit', 'reset', 'image'].includes(ty)) return 'button'; if (ty === 'checkbox') return 'checkbox';
    if (ty === 'radio') return 'radio'; if (ty === 'range') return 'slider'; return 'textbox'; }
  if (e.isContentEditable) return 'textbox'; if (t === 'img') return 'img'; if (helpNote(e)) return 'note'; return 'button'; };
const labelOf = e => { let s = e.getAttribute('aria-label'); if (norm(s)) return s;
  const lb = e.getAttribute('aria-labelledby');
  if (lb) { s = lb.split(/\s+/).map(id => { const x = e.getRootNode().getElementById(id); return x ? x.innerText : ''; }).join(' ');
    if (norm(s)) return s; }
  const t = e.tagName.toLowerCase();
  if (['input', 'select', 'textarea'].includes(t)) {
    if (e.id) { const l = e.getRootNode().querySelector('label[for="' + CSS.escape(e.id) + '"]');
      if (l) { const c = l.cloneNode(true); c.querySelectorAll('select,textarea,option,input').forEach(x => x.remove());
        if (norm(c.textContent)) return c.textContent; } }
    const pl = e.closest('label');
    if (pl) { const c = pl.cloneNode(true); c.querySelectorAll('select,textarea,option,input').forEach(x => x.remove());
      if (norm(c.textContent)) return c.textContent; } }
  return ''; };
// A date or a time drawn as one little box for each part of it: [part, what it is] in order, else nothing.
const partsOf = e => { if (e.getAttribute('role') !== 'spinbutton' || e.tagName === 'INPUT') return []; let all = [];
  for (let b = above(e), k = 0; b && k < 6 && all.length < 2; k++, b = above(b)) all = [...b.querySelectorAll('[role=spinbutton]')];
  if (!all.includes(e)) return []; const mid = all.length / 2, sig = xs => xs.map(x => x.getAttribute('aria-valuemax')).join();
  if (mid >= 2 && sig(all.slice(0, mid)) === sig(all.slice(mid))) all = all.indexOf(e) < mid ? all.slice(0, mid) : all.slice(mid);  // from and to
  if (all.length < 2 || all.length > 7) return [];
  const most = x => +x.getAttribute('aria-valuemax'), dated = all.some(x => most(x) === 31 || most(x) > 99), seen = new Set();
  const kind = x => { const n = most(x), said = low(x.getAttribute('data-type')); const it = /^(month|day|year|hour|minute|second)$/.test(said) ? said : said === 'dayperiod' ? 'half' :
      n === 1 ? 'half' : n === 59 ? (seen.has('minute') ? 'second' : 'minute') : n > 99 ? 'year' : n === 12 && dated && !seen.has('month') ? 'month' :
      [11, 12, 23, 24].includes(n) ? 'hour' : n >= 28 && n <= 31 ? 'day' : ''; seen.add(it); return it; };
  const out = all.map(x => [x, kind(x)]); return out.every(p => p[1]) && seen.size === out.length ? out : []; };
const partsName = ps => { let s = '', box = null; for (let b = above(ps[0][0]), k = 0; b && !norm(s) && k < 6; k++, b = above(b)) if (ps.every(p => b.contains(p[0]))) { box = b; s = labelOf(b); }
  const more = norm((ps[0][0].getAttribute('aria-label') || '').split(',').slice(1).join(' ')); let n = norm(s) || (ps.some(p => p[1] === 'day') ? 'Date' : 'Time');
  if (more) return low(n).includes(low(more)) ? n : n + ', ' + more;  // "month, Start Date"
  const near = box && norm(s) ? [...box.querySelectorAll('[role=spinbutton]')].filter(x => ps.every(p => p[0] !== x)) : [];
  if (near.length === ps.length) n += ps[0][0].compareDocumentPosition(near[0]) & Node.DOCUMENT_POSITION_FOLLOWING ? ', start' : ', end';
  return n; };
// The label of a box that has only a code name, not tied to it (no "for"): the only one in the smallest block that holds this box and no other.
const besideOf = e => { for (let p = e.parentElement, k = 0; p && k < 3; k++, p = p.parentElement) {
  if (p.querySelectorAll('input:not([type=hidden]),textarea,select').length !== 1) return '';
  const l = p.querySelectorAll('label'); if (l.length) return l.length === 1 && !l[0].htmlFor ? norm(l[0].innerText) : ''; }
  return ''; };
const nameOf = e => { const ps = partsOf(e); if (ps.length && ps[0][0] === e) return partsName(ps).slice(0, 80); const t = e.tagName.toLowerCase(); let s = labelOf(e);
  if (norm(s) && !/[\p{L}\p{N}]/u.test(s)) { const l = e.closest('label') || e.id && e.getRootNode().querySelector('label[for="' + CSS.escape(e.id) + '"]');  // a star
    s = e.getAttribute('title') || l && (l.getAttribute('title') || l.getAttribute('aria-label')) || s; }
  if (!norm(s) && ['input', 'textarea', 'select'].includes(t)) { const ty = (e.getAttribute('type') || '').toLowerCase();
    if (['button', 'submit', 'reset'].includes(ty)) s = e.value;
    else s = e.getAttribute('placeholder') || e.getAttribute('title') || e.getAttribute('name') && besideOf(e) || e.getAttribute('name') || ''; }
  if (!norm(s) && !e.matches(INTERACTIVE)) { const l = e.querySelector('[aria-label]'); if (l) s = l.getAttribute('aria-label'); }  // a picture of a cup
  if (!norm(s) && t !== 'select') s = e.innerText || (helpNote(e) ? '' : e.textContent) || '';
  if (e.getAttribute('role') === 'treeitem' && !labelOf(e)) s = norm(s) && s.trim().split('\n')[0];  // not the whole branch under it
  if (!norm(s) && hostOf(e)) s = slotText(e) || (t === 'button' && (hostOf(e).getAttribute('aria-label') || hostOf(e).getAttribute('label'))) || '';
  if (!norm(s) && t === 'img') s = e.alt || '';
  if (!norm(s)) { const img = e.querySelector && e.querySelector('img[alt]:not([alt=""]),img[title]:not([title=""])'); s = (img && (img.alt || img.title)) || e.getAttribute('title') || ''; }
  if (!norm(s) && (t === 'a' || t === 'button' || e.getAttribute('role') === 'button')) {
    const img = e.querySelector && e.querySelector('img[src]');
    const src = img && img.getAttribute('src') || '';
    if (src && !/^data:/i.test(src)) {
      const stem = src.split(/[?#]/)[0].split('/').pop().replace(/\.[^.]+$/, '').replace(/[_-]+/g, ' ').trim();
      if (/[a-z]{2}/i.test(stem) && !/^[0-9a-f]{8,}$/i.test(stem) && !/^(?:spacer|pixel|blank|dot|transparent|1x1)$/i.test(stem)) s = stem;
    }
    if (!norm(s) && t === 'a') { const m = (e.getAttribute('href') || '').match(/^javascript:.*\.(submit|reset)\s*\(/i); if (m) s = m[1].toLowerCase(); }
  }
  if (!norm(s) && helpNote(e)) s = 'note shown on hover';
  return norm(s).slice(0, 80); };
// Text cut short with dots: the whole of it from a tooltip, else nothing (half a title is a wrong answer).
const whole = (v, e) => { const cut = v.match(/^(.+?)\s*(?:\.{3}|\u2026)$/); if (!cut) return v || null;
  const tip = e.closest('[title]') || e.querySelector('[title]'); const full = norm(tip && tip.getAttribute('title'));
  return low(full).startsWith(low(cut[1])) ? full : null; };
let LINE_COUNT = null;  // how often each line occurs on the page: a badge on every card ("Free shipping") names nothing
const lineCount = () => { if (!LINE_COUNT) { LINE_COUNT = new Map();
  for (const l of pageText().split('\n')) { const k = low(l); if (k) LINE_COUNT.set(k, (LINE_COUNT.get(k) || 0) + 1); } }
  return LINE_COUNT; };
const above = e => e.parentElement || hostOf(e);  // out of a web component too
const nearOf = (e, name) => { const own = low(name); let p = above(e);
  if (e.getAttribute('role') === 'option' && e.hasAttribute('aria-label')) {  // "Vienna", and in it "Austria" or "Virginia, USA"
    const more = (e.innerText || '').split('\n').map(norm).filter(x => x.length > 1 && !own.includes(low(x))); if (more.length) return more.join(' ').slice(0, 60); }
  for (let k = 0; p && k < 6; k++, p = above(p)) { const txt = p.shadowRoot ? textDeep(p) : p.innerText || ''; if (txt.length > 700) return '';
    const lines = txt.split('\n').map(norm).filter(x => x && low(x) !== own && x.length > 1);
    if (lines.length) { const once = lines.find(x => lineCount().get(low(x)) === 1); return (once || lines[0]).slice(0, 60); } }
  return ''; };
const candsOf = e => { const out = []; const t = e.tagName.toLowerCase();
  for (const a of ['data-test', 'data-testid', 'data-test-id', 'data-qa', 'id', 'name']) { const v = e.getAttribute(a);
    if (!v || /\d{5,}|[0-9a-f]{8,}/i.test(v) || v.length > 80) continue;
    out.push(a === 'id' ? '#' + CSS.escape(v) : t + '[' + a + '="' + v.replace(/"/g, '\\"') + '"]'); }
  const href = t === 'a' && e.getAttribute('href'); if (href && href.length < 120 && !href.startsWith('javascript')) out.push('a[href="' + href.replace(/"/g, '\\"') + '"]');
  return out.slice(0, 4); };
// What text boxes hold: the result of a converter or an encoder is often put into one, and no page text shows it.
const boxes = () => every('textarea,input').filter(e => norm(e.value) && e.getClientRects().length &&
  (e.tagName === 'TEXTAREA' || ['text', 'search', 'number', 'tel', 'email', 'url', ''].includes((e.getAttribute('type') || '').toLowerCase())))
  .slice(0, 40).map(e => [nameOf(e) || nearOf(e, '') || e.id || '', norm(e.value).slice(0, 2000), e.readOnly || e.disabled]);
// What only a picture, a symbol or a tooltip says ("4.6 out of 5 stars", "Not included", the date behind "3 weeks ago"), and
// what it stands beside: the row and column of a table, else the heading of its card.
const signs = () => { const out = [], seen = new Set(), body = document.body; if (!body) return out;
  const plainName = /^(?:image|img|icon|logo|photo|picture|thumbnail|avatar|banner|placeholder|decorative|item|product|poster|cover|arrow|chevron.*)$|\.(?:png|jpe?g|svg|webp|gif)$/i;
  const words = e => norm(e.textContent.length > 4000 ? '' : e.innerText || '');
  const cellOf = e => { const c = e.closest('td,th,[role=cell],[role=gridcell]'), r = c && c.parentElement; if (!r) return null; const all = [...r.children], at = all.indexOf(c);
    const top = (e.closest('table,[role=table],[role=grid]') || r.parentElement).querySelector('tr,[role=row]');
    const head = top && top !== r && top.children.length === all.length && at ? words(top.children[at]) : '';
    return [at ? words(all[0]) : '', head].map(x => x.slice(0, 60)).filter(Boolean).join(', '); };
  const cardOf = (e, says) => { let first = '', p = above(e);
    for (let k = 0; p && p !== body && k < 7; k++, p = above(p)) { if (p.textContent.length > 1500) break;
      const names = sel => [...p.querySelectorAll(sel)].filter(h => /\p{L}{2}/u.test(words(h)) && low(words(h)) !== says);
      const before = xs => xs.filter(h => e.compareDocumentPosition(h) & Node.DOCUMENT_POSITION_PRECEDING).pop();
      const heads = names('h1,h2,h3,h4,h5,h6'), h = before(heads) || heads[0] || before(names('a[href]')); if (h) return words(h).slice(0, 80);
      first = first || (p.innerText || '').split('\n').map(norm).find(x => /\p{L}{2}/u.test(x) && low(x) !== says) || ''; }
    return first.slice(0, 80); };
  for (const e of every('[role=img],img[alt],svg,[title]:not(iframe),[aria-label]:not(iframe):not(a):not(button):not(input):not(select):not(textarea):not([role]),time[datetime]').slice(0, 1500)) {
    if (out.length >= 150) break;
    if (e.matches(INTERACTIVE) && !e.matches('img') || PLACED.has(e.shadowRoot)) continue;
    const text = e.tagName === 'IMG' || e.tagName === 'svg' ? '' : words(e), time = e.tagName === 'TIME';
    if (/[\p{L}\p{N}]/u.test(text) && !(time || e.tagName === 'ABBR')) continue;  // it says something itself
    const own = e.tagName === 'svg' ? [...e.children].find(c => c.tagName === 'title') : null;
    const says = norm(e.getAttribute('aria-label') || (own && own.textContent) || e.getAttribute('title') || e.getAttribute('alt') || (time && e.getAttribute('datetime')) || '');
    if (!/[\p{L}\p{N}]/u.test(says) || says.length > 120 || plainName.test(says) || low(says) === low(text)) continue;
    if (time && (/\d{4}/.test(text) || !/\d{4}/.test(says))) continue;
    if (e.closest('a,button,[role=button],[role=link],[aria-hidden=true],nav') || !e.getClientRects().length || !shownNow(e)) continue;
    let at = cellOf(e) || cardOf(e, low(says)); if (time) at = norm(at.replace(text, ''));
    if (!at) { const h = every('h1'); at = h.length === 1 ? words(h[0]).slice(0, 80) : ''; }
    if (!at) continue;
    const line = low(at + '|' + says);
    if (seen.has(line) || low(at).includes(low(says)) || LOWTEXT(says)) continue;
    seen.add(line); out.push([at, says]); }
  return out; };
const shownNow = e => { const s = getComputedStyle(e); return s.visibility !== 'hidden' && s.opacity !== '0'; };
const LOWTEXT = says => lineCount().has(low(says));  // a line of the page says it already
const specOf = e => { const name = nameOf(e); return { role: roleOf(e), name, near: partsOf(e).length ? '' : nearOf(e, name), tag: e.tagName.toLowerCase(),
  type: (e.getAttribute('type') || '').toLowerCase(), cands: candsOf(e) }; };
const maskd = s => low(s).replace(/\d+(?:[.,]\d+)*/g, '#');  // "$1,025" and "$885.95" are both a price
const holds = (t, v) => { const a = low(t), b = low(v); for (let i = a.indexOf(b); i >= 0; i = a.indexOf(b, i + 1))
    if (!/[a-z0-9]/.test((a[i - 1] || '') + (a[i + b.length] || ''))) return true; return false; };
// `firm`: the values from the task in the name and the nearby text. Other numbers may differ (a price), these never do.
const firm = (spec, k, t) => ((spec.firm || {})[k] || []).every(v => holds(t, v));
const same = (spec, e, loose) => { if (roleOf(e) !== spec.role) return false; const n = nameOf(e);
  if (loose && !firm(spec, 'name', n)) return false;
  if (spec.name && (loose ? maskd(n) !== maskd(spec.name) : low(n) !== low(spec.name))) return false;
  if (spec.near) { const nr = nearOf(e, n); if (loose ? maskd(nr) !== maskd(spec.near) : low(nr) !== low(spec.near)) return false;
    if (loose && !firm(spec, 'near', nr)) return false; }
  return true; };
// A month or a day of the week as a table may write it: "Jan" for January, "Tuesday" for Tue.
const alsoCalled = v => { const n = low(v).replace(/\.$/, ''), all = ['january', 'february', 'march', 'april', 'june', 'july', 'august', 'september', 'october', 'november', 'december',
    'monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday'];
  const it = all.find(x => x === n || x.slice(0, 3) === n || x === 'september' && n === 'sept'); return it ? [...new Set([v, it, it.slice(0, 3), ...(it === 'september' ? ['sept'] : [])])] : [v]; };
// Elements whose whole visible text is `name`, innermost only: for a control that looks like plain text.
const plainAll = name => { const n = low(name); const hit = [...(document.body ? document.body.querySelectorAll('*') : []), ...roots().flatMap(r => [...r.querySelectorAll('*')])].filter(e => vis(e) &&
    !['SCRIPT', 'STYLE'].includes(e.tagName) && (e.innerText || '').length <= n.length + 20 && low(e.innerText) === n);
  return hit.filter(e => !hit.some(x => x !== e && e.contains(x))); };
// A list of choices says every unit or size there is: that names nothing.
const isChoice = (e, v) => [...e.querySelectorAll('option')].some(o => low(o.text) === v);
const says = (e, v) => (e.shadowRoot ? textDeep(e) : e.innerText || '').split('\n').some(l => low(l) === v) && !isChoice(e, v);
// Of the elements `kin`, those in the smallest block that has a line saying `value`: the button in the card of the
// product the task names. Two separate blocks that say it: nothing, since either could be meant.
const inBlock = (kin, value) => { const v = low(value); const home = new Map();
  for (const e of kin) { let p = above(e); while (p && p !== document.documentElement && !says(p, v)) p = above(p);
    if (p && p !== document.documentElement) home.set(e, p); }
  const blocks = [...new Set(home.values())]; const least = blocks.filter(b => !blocks.some(x => x !== b && b.contains(x)));
  return least.length === 1 ? kin.filter(e => home.get(e) === least[0]) : []; };
// The links that lead where the route goes.
const byAddress = (spec, shown = true) => { const key = u => { try { const x = new URL(u, location.href); return x.host !== location.host ? '' :
    decodeURIComponent(x.pathname + x.search).toLowerCase().replace(/[\s_+-]+/g, '-').replace(/\/$/, ''); } catch (err) { return ''; } };
  const to = key(spec.goes), hit = (shown ? listed().filter(vis) : [...document.querySelectorAll('a[href]')]).filter(e => e.tagName === 'A' && e.getAttribute('href') && to);
  if (!to.includes('~0~')) return hit.filter(e => key(e.href) === to);
  // the thing's own number is in the address ("/element/~0~/gallium"): whichever this page gives, if it is one alone
  const rx = new RegExp('^' + to.split('~0~').map(x => x.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('\\d+') + '$'); const own = hit.filter(e => rx.test(key(e.href)));
  return new Set(own.map(e => key(e.href))).size === 1 ? own : []; };
// links that lead somewhere, not the "#" some pictures have; and whether several all lead to one place
const leads = es => es.filter(e => !(e.tagName === 'A' && e.href.split('#')[0] === location.href.split('#')[0] && /#/.test(e.href)));
const oneAddress = es => es.length && es.every(e => e.tagName === 'A' && /^https?:/.test(e.href)) && new Set(es.map(e => e.href.split('#')[0])).size === 1;
const findAny = (spec) => {
  if (spec.goes && spec.goes_first) { const hit = byAddress(spec); if (hit.length) return [hit.slice(0, 1), 'address'];
    const shut = byAddress(spec, false); if (shut.length) return [shut.slice(0, 1), 'menu'];
    if (spec.numbered) return [[], 'none']; }  // its own words ("Ga") are another thing's  // only in a menu that is closed now
  if (spec.within) { const bare = Object.assign({}, spec, {near: ''}); const pool = spec.plain ? plainAll(spec.name) : listed().filter(vis);
    for (const loose of [false, true]) { const kin = pool.filter(e => same(bare, e, loose)); if (kin.length) return [inBlock(kin, spec.within), 'within']; }
    return [[], 'none']; }  // never a button of another card
  if (spec.plain) { const all = plainAll(spec.name); const hit = all.filter(e => same(spec, e, false)); return [hit.length ? hit : all, 'text']; }
  for (const c of spec.cands || []) { let els = []; try { els = every(c).filter(vis); } catch (err) { continue; }
    const hit = els.filter(e => same(spec, e, false)); if (hit.length) return [hit, 'css']; }
  const all = listed().filter(vis);
  let hit = all.filter(e => same(spec, e, false)); if (hit.length) return [hit, 'name'];
  hit = all.filter(e => same(spec, e, true));  // the numbers in it may differ
  // the one of just that name ("Octet 2"), but not where another stands beside what this one stood beside ("9 reviews" under "Top rated")
  if (hit.length !== 1 && spec.near && !((spec.firm || {}).near || []).length) { const own = all.filter(e => same(Object.assign({}, spec, {near: ''}), e, false));
    if (own.length === 1 && (!hit.length || hit.includes(own[0]))) return [own, 'no-near']; }
  if (hit.length) return [hit, 'loose'];
  // The task names the link, and what stood near it was about the first one ("FC Bayern Munich"): every link of that name
  // leads to the same place (a picture and a name in one card).
  if (((spec.firm || {}).name || []).length && spec.role === 'link' && !((spec.firm || {}).near || []).length) {
    hit = all.filter(e => same(Object.assign({}, spec, {near: ''}), e, false)); hit = leads(hit); if (oneAddress(hit)) return [hit.slice(0, 1), 'one-address']; }
  // the task's value with another sign before it ("\u00a3 Pound Sterling", "\u20ac Euro"): all its letters and numbers agree
  if (((spec.firm || {}).name || []).length) { const bare = t => maskd(t).replace(/[^\p{L}\p{N}#]+/gu, ' ').trim();
    hit = all.filter(e => roleOf(e) === spec.role && bare(nameOf(e)) === bare(spec.name) && firm(spec, 'name', nameOf(e)));
    if (hit.length === 1) return [hit, 'signs'];
    // Exact two-word alphabetic name written inverted with a comma ("Edward Mannock" <-> "Mannock, Edward")
    const fw = ((spec.firm || {}).name || []).length === 1 ? low(spec.name).split(' ').filter(Boolean) : [];
    if (fw.length === 2 && fw.every(w => /^[\p{L}'’-]{2,}$/u.test(w))) {
      const inv = fw[1] + ', ' + fw[0];
      hit = all.filter(e => roleOf(e) === spec.role && low(nameOf(e)) === inv);
      if (hit.length === 1) return [hit, 'inverted'];
    } }
  // "Mannock, Edward Corringham" for "Mannock, Edward", when no other of that name is there
  if (spec.last_first) { const n = low(spec.name) + ' '; hit = all.filter(e => roleOf(e) === spec.role && low(nameOf(e)).startsWith(n) && /^[\p{L}.'’ -]+$/u.test(low(nameOf(e)).slice(n.length)));
    if (hit.length === 1 || oneAddress(hit)) return [hit.slice(0, 1), 'lead']; }
  if (spec.lead) {  // a card named by the task value, then text that may grow ("Out of stock"): the value leads, the next
    // word agrees and the learned rest follows in order
    const L = low(spec.lead), toks = s => maskd(s).split(' ').filter(Boolean);
    const want = low(spec.name).startsWith(L) ? toks(low(spec.name).slice(L.length)) : null;
    if (want && want.length) { hit = all.filter(e => { if (roleOf(e) !== spec.role) return false; const ln = low(nameOf(e));
      if (!ln.startsWith(L) || /[a-z0-9]/.test(ln.charAt(L.length))) return false;
      const have = toks(ln.slice(L.length)); if (want.length && have[0] !== want[0]) return false;
      let j = 0; for (const t of have) if (j < want.length && t === want[j]) j++; return j === want.length; });
      if (hit.length) return [hit, 'lead']; }
    // a suggestion: the name on a line of its own, then a description that is different for each thing
    hit = all.filter(e => roleOf(e) === spec.role && says(e, L)); if (hit.length === 1) return [hit, 'line'];
    if (spec.role === 'option' && (spec.sure || /^\S*\d\S*$/.test(L))) {  // a suggestion for a code, then what it stands for ("04609 Bar Harbor, ME")
      hit = all.filter(e => roleOf(e) === 'option' && low(nameOf(e)).startsWith(L) && !/[a-z0-9]/.test(low(nameOf(e)).charAt(L.length)) &&
        (e.tagName !== 'A' || /\d/.test(L)));  // a link would be taken at its word: "Moth Trap" for "Moth"
      if (hit.length === 1) return [hit, 'lead']; }
    // the name in an element of its own, then words that belong to it ("<b>Garden Tiger</b> <i>Arctia caja</i>")
    hit = all.filter(e => e.tagName === 'A' && roleOf(e) === spec.role && low(nameOf(e)).startsWith(L) &&
      [...e.querySelectorAll('*')].some(x => low(x.innerText) === L));
    if (hit.length && (spec.first_named || new Set(hit.map(e => e.href)).size === 1)) return [hit.slice(0, 1), 'lead']; }
  if (spec.code) {  // the code in the row that names the thing, when its address has that code
    const v = low(((spec.firm || {}).near || [])[0] || ''); const cell = e => { const row = e.closest('tr,li,[role=row]');
      return !!row && !!v && [...row.querySelectorAll('*')].some(x => x !== e && low(x.innerText) === v); };
    hit = all.filter(e => e.tagName === 'A' && /^\S*\d\S*$/.test(norm(nameOf(e))) && low(decodeURIComponent(e.href)).includes(low(nameOf(e))) && cell(e));
    if (oneAddress(hit)) return [hit.slice(0, 1), 'code']; }
  // the value between a short code and a number of its own ("W Tungsten#74", "Os Osmium#76")
  if (((spec.firm || {}).name || []).length === 1 && ['link', 'option'].includes(spec.role)) { const cut = t => maskd(t).split(/[^\p{L}\p{N}#]+/u).filter(Boolean); const v = cut(spec.firm.name[0]);
    const rest = t => { const w = cut(t.replace(/#/g, ' ')), i = w.findIndex((x, n) => v.every((y, k) => w[n + k] === y)); return i < 0 ? null : [w.slice(0, i), w.slice(i + v.length)]; };
    const was = rest(spec.name); if (was && was[0].length === 1 && was[0][0].length < 4 && was[1].length && was[1].every(x => x === '#')) {
      hit = all.filter(e => { const now = roleOf(e) === spec.role && rest(nameOf(e)); return now && now[0].length === 1 && now[0][0].length < 4 && now[1].join() === was[1].join(); });
      if (oneAddress(hit)) return [hit.slice(0, 1), 'code']; } }
  if (spec.goes) {  // other words around the value ("409 Conflict", "425 Too Early"), but the link leads where the route goes
    hit = byAddress(spec); if (hit.length) return [hit.slice(0, 1), 'address']; }
  // the name, then figures or details of it ("Dell Chromebook 11 3120 (11.6\", ...)"), when one place alone is called so. Not
  // the name, then another word: a "Moth Trap" is no moth and an "iPhone 15 Pro" is not the iPhone 15.
  if (spec.starts) { const S = low(spec.starts); hit = all.filter(e => roleOf(e) === 'option' && low(nameOf(e)).startsWith(S) && /^\s?[,(\u2013-]|^$/.test(low(nameOf(e)).slice(S.length)));
    if (hit.length) return [hit, 'starts']; }
  if (spec.lead && spec.role === 'link') { const L = low(spec.lead);
    hit = all.filter(e => e.tagName === 'A' && low(nameOf(e)).startsWith(L) && /^\s*[-\u2013,:(\/|\d]/.test(low(nameOf(e)).slice(L.length)) &&
      !/\d$/.test(L + (/^\d/.test(low(nameOf(e)).slice(L.length)) ? '' : 'x')));
    if (oneAddress(hit)) return [hit.slice(0, 1), 'lead']; }
  if (spec.menu) {  // in a part of the menu that this route does not open: the link says where it leads, if there is one such place
    const here = location.href.split('#')[0]; hit = every('a[href]').filter(e => !vis(e) && low(nameOf(e)) === low(spec.name) &&
      /^https?:/.test(e.href) && e.host === location.host && e.href.split('#')[0] !== here);
    if (hit.length && new Set(hit.map(e => e.href)).size === 1) return [hit.slice(0, 1), 'menu']; }
  return [[], 'none']; };
// "the 2025 report": a number that the task itself says, and the saved name too, is not one of the things that may differ
const findAll = (spec) => { const [hit, how] = findAny(spec);
  return ['address', 'menu'].includes(how) || hit.every(e => { const has = low(nameOf(e)).split(/[^a-z0-9.,]+/).map(x => x.replace(/^[.,]+|[.,]+$/g, '')); return (spec.must || []).every(v => has.includes(v)); }) ? [hit, how] : [[], 'none']; };
"""

OBSERVE_JS = "([start, words, mark = true]) => {" + _PRELUDE + r"""
  if (mark) every('[data-compass-i]').forEach(e => e.removeAttribute('data-compass-i'));
  const markedEls = new Set();
  const els = []; const first = start || 0; let i = first; let pool = listed(); const most = %d;
  const has = (t, w) => (' ' + low(t).replace(/[^\p{L}\p{N}]+/gu, ' ') + ' ').includes(' ' + w + ' ');
  if (pool.length > most && (pool = pool.filter(vis)).length > most) {
    // Not all can be listed. First what stands in an open dialog (it is often last on the page), then what takes input,
    // what the task names (the rarer the word, the better), what is on the screen now, and the rest from the top.
    const at = new Map(pool.map((e, n) => [e, n])); const keep = new Set();
    const add = (es, room) => { for (const e of es) { if (keep.size >= most || room <= 0) break; if (!keep.has(e)) { keep.add(e); room--; } } };
    const box = pool.filter(e => closestDeep(e, 'dialog[open],[role=dialog],[role=alertdialog],[aria-modal=true]'));
    const opts = pool.filter(e => e.getAttribute('role') === 'option' || e.closest('[role=listbox]'));
    add(box, most);
    add(opts, 40);
    add(pool.filter(e => ['SELECT', 'TEXTAREA', 'INPUT'].includes(e.tagName)), 50);
    const told = new Map(); const said = new Map(words.map(w => [w, 0]));
    for (const e of pool) { const t = (e.innerText || e.getAttribute('aria-label') || e.getAttribute('title') ||
        [...(e.labels || [])].map(l => l.innerText).join(' ')).slice(0, 120);  // the words of a checkbox stand beside it
      const ws = words.filter(w => has(t, w)); if (ws.length) { told.set(e, ws); ws.forEach(w => said.set(w, said.get(w) + 1)); } }
    const worth = e => told.get(e).reduce((n, w) => n + 1 / said.get(w), 0);
    add([...told.keys()].sort((x, y) => worth(y) - worth(x) || at.get(x) - at.get(y)), 40);
    // "Web file" in every row of a table: only the row says of what. The rows that the task names best, by the same rule
    const own = new Map(); for (const e of pool) { const t = e.tagName === 'A' && low(e.innerText); if (t) own.has(t) ? own.get(t).push(e) : own.set(t, [e]); }
    const rows = new Map(); for (const e of [...own.values()].filter(x => x.length > 5).flat()) { const row = e.closest('tr,li,[role=row]'); if (row) rows.has(row) ? rows.get(row).push(e) : rows.set(row, [e]); }
    const says = new Map([...rows.keys()].map(r => { const t = (r.innerText || '').slice(0, 200); return [r, words.filter(w => has(t, w))]; }));
    const many = new Map(words.map(w => [w, [...says.values()].filter(ws => ws.includes(w)).length]));
    const fits = r => says.get(r).reduce((n, w) => n + 1 / many.get(w), 0);
    add([...rows.keys()].filter(r => says.get(r).length).sort((x, y) => fits(y) - fits(x)).flatMap(r => rows.get(r)), 20);
    add(pool.filter(e => e.tagName === 'BUTTON'), 30);
    add(pool.filter(e => { const r = e.getBoundingClientRect(); return r.bottom > 0 && r.top < innerHeight; }), most);
    add(pool, most);
    const top = new Set(box); pool = [...keep].sort((x, y) => (top.has(y) - top.has(x)) || at.get(x) - at.get(y)); }
  else if (pool.some(e => closestDeep(e, 'dialog[open],[role=dialog],[role=alertdialog],[aria-modal=true]'))) {
    const box = new Set(pool.filter(e => closestDeep(e, 'dialog[open],[role=dialog],[role=alertdialog],[aria-modal=true]')));
    pool = [...pool.filter(e => box.has(e)), ...pool.filter(e => !box.has(e))];
  }
  const isDropdownList = e => {
    if (!/^dropdown$/i.test(e.getAttribute('data-toggle') || e.getAttribute('data-bs-toggle') || '')) return false;
    const g = e.parentElement, p = g && g.parentElement;
    const s = (g && g.querySelector('select')) || (p && p.querySelectorAll('[data-toggle=dropdown],[data-bs-toggle=dropdown]').length === 1 && p.querySelector('select'));
    if (s && !vis(s)) return true;
    const m = g && g.querySelector('.dropdown-menu,ul');
    return !!(m && m.querySelector('input[type=radio],input[type=checkbox],[role=option]') && !m.querySelector('a[href]:not([href^="#"]):not([href^="javascript:"])'));
  };
  for (const e of pool) {
    if (i - first >= most) break; if (!vis(e)) continue; const parts = partsOf(e); if (parts.length && parts[0][0] !== e) continue;
    const sp = specOf(e); const t = sp.tag;
    if (!sp.name && !['input', 'select', 'textarea'].includes(t) && !sp.cands.length) continue;
    if (mark) e.setAttribute('data-compass-i', String(i));
    markedEls.add(e);
    const o = Object.assign({ i }, sp);
    const chromeEl = closestDeep(e, 'header,nav,footer,[role=banner],[role=navigation],[role=contentinfo]');
    if (chromeEl && !closestDeep(chromeEl, 'main,article,section,aside,form,dialog,[role=main],[role=dialog],[role=alertdialog],[aria-modal=true]') && !chromeEl.querySelector('main,[role=main]')) o.chrome = 1;
    if (['input', 'textarea'].includes(t)) { o.value = sp.type === 'password' ? (e.value ? '(filled)' : '') : (e.value || '').slice(0, 60); }
    if (['checkbox', 'radio'].includes(sp.role) || sp.role === 'switch') o.checked = !!(e.checked || e.getAttribute('aria-checked') === 'true');
    if (t === 'select') { const all = [...e.options].map(x => norm(x.text)); const named = all.length > 12 ? all.filter(t => words.some(w => has(t, w))) : [];
      o.options = [...named, ...all.filter(t => !named.includes(t))].slice(0, 25); o.first_opts = all.slice(0, 8); o.many = all.length; o.last = all[all.length - 1]; o.value = norm((e.selectedOptions[0] || {}).text || ''); }
    if (sp.role === 'slider' && t !== 'input') o.value = e.getAttribute('aria-valuenow') || '';
    if (t === 'select' && e.multiple) o.value = [...e.selectedOptions].map(x => norm(x.text)).join('; ');
    if (t === 'a') o.href = (e.getAttribute('href') || '').slice(0, 100);
    if (e.disabled || e.getAttribute('aria-disabled') === 'true') o.disabled = true;
    if (closestDeep(e, 'dialog[open],[role=dialog],[role=alertdialog],[aria-modal=true]')) o.in_dialog = true;
    if ((t === 'input' ? e.readOnly || /^date.?picker/i.test(e.className) && e.disabled : t === 'button' || e.getAttribute('role') === 'button') &&
      (!/\d:\d\d/.test(o.name) || /\bdate (and|&) time\b/i.test(o.name)) && !/^(tab|menuitem|option|link|checkbox|radio|switch)$/.test(o.role) && /\bdates?\b|date-?picker|flatpickr|calendar|\barriv|\bdepart|check-?(in|out)\b/i.test([o.name, e.id, e.getAttribute('name'),
        pool.filter(x => x.className === e.className).length < 3 && e.className, e.placeholder].join(' '))) o.calendar = true;  // one of many alike is an entry of the picker
    if (parts.length) { const is = parts.map(p => p[1]), holds = parts.some(p => p[0].getAttribute('aria-valuenow'));
      o.parts = [is.includes('month') && 'date', is.includes('minute') && 'time'].filter(Boolean).join(' and '); if (holds) o.value = parts.map(p => norm(p[0].innerText)).join(' '); }
    if (e.getAttribute('aria-expanded') === 'true') o.expanded = true;
    if (t !== 'select' && (sp.role === 'combobox' || e.getAttribute('aria-haspopup') === 'listbox' || isDropdownList(e)) &&  // not a box to type in, as for a search
      (t !== 'input' && t !== 'textarea' || e.readOnly || e.getAttribute('inputmode') === 'none' || e.offsetWidth < 40 || +getComputedStyle(e).opacity === 0)) o.list = true;
    const ariaInvalid = e.getAttribute('aria-invalid') === 'true';
    const nativeInvalid = !!(['input', 'select', 'textarea'].includes(t) && e.willValidate && e.validity && !e.validity.valid);
    if (ariaInvalid || nativeInvalid) {
      let msg = norm(e.validationMessage || '');
      const errId = e.getAttribute('aria-errormessage') || e.getAttribute('aria-describedby') || '';
      if (!msg && errId) {
        const errEl = e.getRootNode().getElementById(errId.split(/\s+/)[0]);
        if (errEl) msg = norm(errEl.innerText || errEl.textContent || '');
      }
      o.invalid = (msg || 'invalid').slice(0, 120);
    }
    els.push(o); i++; }
  const alerts = every('[role=alert],[aria-live=assertive]').filter(vis)
    .map(e => norm(textDeep(e)).slice(0, 160)).filter(Boolean).slice(0, 5);
  const visuals = [];
  for (const root of [document]) {
    if (mark) root.querySelectorAll('[data-compass-v]').forEach(e => e.removeAttribute('data-compass-v'));
    let vi = 0;
    for (const ve of root.querySelectorAll('canvas,svg')) {
      if (visuals.length >= 4) break;
      const tag = ve.tagName.toLowerCase();
      // Cheap attribute pre-filter BEFORE vis(ve) avoids forced layout reflows on icon-heavy SVG pages
      if (tag === 'svg' && !ve.getAttribute('aria-label') && !ve.getAttribute('role') && !ve.id && !ve.onclick && !ve.getAttribute('onclick')) continue;
      if (!vis(ve)) continue;
      if (tag === 'svg' && (mark ? ve.querySelector('[data-compass-i]') : [...markedEls].some(m => ve.contains(m)))) continue;
      const r = ve.getBoundingClientRect();
      if (r.width < 60 || r.height < 40) continue;
      if (r.bottom <= 0 || r.top >= innerHeight || r.right <= 0 || r.left >= innerWidth) continue;
      if (mark) ve.setAttribute('data-compass-v', String(vi));
      const label = norm(ve.getAttribute('aria-label') || ve.getAttribute('title') || ve.id || tag).slice(0, 60);
      visuals.push({
        v: vi,
        tag,
        label,
        selector: '[data-compass-v="' + vi + '"]',
        x: Math.round(r.x),
        y: Math.round(r.y),
        width: Math.round(r.width),
        height: Math.round(r.height),
      });
      vi++;
    }
  }
  const viewport = {
    width: innerWidth || document.documentElement.clientWidth || 0,
    height: innerHeight || document.documentElement.clientHeight || 0,
    scroll_x: scrollX || pageXOffset || 0,
    scroll_y: scrollY || pageYOffset || 0,
    dom_count: document.body ? document.body.getElementsByTagName('*').length : 0,
  };
  const text = pageText();
  const hasDialog = every('dialog[open],[role=dialog],[role=alertdialog],[aria-modal=true]').some(vis);
  const chromeEls = hasDialog ? [] : [...document.querySelectorAll('header,nav,footer,[role=banner],[role=navigation],[role=contentinfo]')].filter(
    e => vis(e) && !closestDeep(e, 'main,article,section,aside,form,dialog,[role=main],[role=dialog],[role=alertdialog],[aria-modal=true],[role=alert]') && !e.querySelector('main,[role=main],[role=alert]')
  );
  const chrome_text = chromeEls.map(e => (e.innerText || '').trim()).filter(Boolean).join('\n');
  const screen = [];  // what a scroll brought into view
  if (text.length > %d && scrollY > 0) { const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT); const r = document.createRange(); let n;
    while ((n = w.nextNode()) && screen.length < 200) { const t = norm(n.data); if (t.length < 4) continue; r.selectNodeContents(n);
      const b = r.getBoundingClientRect(); if (b.height && b.bottom > 0 && b.top < innerHeight) screen.push(t); } }
  return { url: location.href, title: document.title, els, text: text.slice(0, %d), chrome_text: chrome_text.slice(0, %d), full: text.length, boxes: boxes(), signs: signs(), screen, alerts, visuals, viewport };
}""" % (MAX_ELEMENTS, TEXT_CHARS, PAGE_CHARS, PAGE_CHARS)

# The lines in the blocks around an element: one of them may be the thing the task names. An element that is the only one
# of its name needs no card to be found, so for it only a small block counts (a card that happens to be alone).
BLOCK_JS = "(i) => {" + _PRELUDE + r"""
  const e = every('[data-compass-i="' + i + '"]')[0]; if (!e) return [];
  const bare = Object.assign(specOf(e), {near: ''}); const alone = listed().filter(vis).filter(x => same(bare, x, false)).length < 2;
  const out = new Set(); let p = above(e);
  for (let k = 0; p && p !== document.body && k < 8; k++, p = above(p)) { const t = p.shadowRoot ? textDeep(p) : p.innerText || ''; if (t.length > 1500 || (alone && t.split('\n').filter(norm).length > 12)) break;
    for (const l of t.split('\n')) { const x = norm(l); if (x.length > 2 && x.length <= 80 && !isChoice(p, low(x))) out.add(x); } }
  return [...out].slice(0, 40);
}"""

# Number the one element whose whole text is ``text`` (in the block that says ``near``), so it can be clicked.
TEXT_EL_JS = "([text, near, i]) => {" + _PRELUDE + r"""
  let hit = plainAll(text); if (near) hit = inBlock(hit, near);
  if (hit.length !== 1) return { n: hit.length };
  hit[0].setAttribute('data-compass-i', String(i));
  // by what it says, not by a label that only a screen reader gets ("Latitude: activate to sort column ascending"): this is how it is found again
  return { n: 1, el: Object.assign({ i, plain: true }, specOf(hit[0]), { name: norm(hit[0].innerText) }) };
}"""

# Which observed elements (by data-compass-i) a spec resolves to, in document order.
PROBE_JS = "(spec) => {" + _PRELUDE + r"""
  const [hit, how] = findAll(spec); return { idx: hit.map(e => e.getAttribute('data-compass-i')), how };
}"""

# Mark the element a spec resolves to so Playwright can act on it with real events.
RESOLVE_JS = "([spec, mark]) => {" + _PRELUDE + r"""
  let [hit, how] = findAll(spec);
  let pick = null;
  if (hit.length === 1) pick = hit[0];
  else if (hit.length > 1 && Number.isInteger(spec.nth) && spec.nth < hit.length && spec.count === hit.length) pick = hit[spec.nth];
  if (spec.option && hit.length > 1) {  // lists that share a name, one for each letter: the only one that offers the value
    const offers = e => !!e.options && [...e.options].some(o => low(o.text) === low(spec.option)); const fit = hit.filter(offers);
    if (fit.length === 1 && !(pick && offers(pick))) pick = fit[0]; }
  if (!pick && spec.first_named) {  // the task names it and the route took the first one so named (a search's top result)
    const nn = how === 'lead' ? hit : listed().filter(vis).filter(e => same(Object.assign({}, spec, {near: ''}), e, false));
    if (nn.length) pick = nn[0]; }
  if (!pick && hit.length > 1 && ((spec.firm || {}).name || []).length) hit = leads(hit);
  if (!pick && hit.length && ((spec.firm || {}).name || []).length && hit.every(e => e.tagName === 'A' && /^https?:/.test(e.href)) &&
      new Set(hit.map(e => e.href.split('#')[0])).size === 1) pick = hit[0];  // a picture and a name that lead to one place
  // the same submit button several times in one form ("Convert Me" after every few boxes): the form is sent the same by each
  if (!pick && hit.length > 1 && hit.every(e => e.form && e.form === hit[0].form && e.type === 'submit' && !e.onclick &&
      ['name', 'value', 'formaction', 'formmethod'].every(k => e.getAttribute(k) === hit[0].getAttribute(k)))) pick = hit[0];
  // buttons that are the same to the letter, one after each box: the one that comes next after the box just filled in
  const at = document.activeElement;
  if ((!pick || spec.box_varies) && hit.length > 1 && at && ['INPUT', 'TEXTAREA', 'SELECT'].includes(at.tagName) && at.form && at.value && hit.every(e => e.form === at.form && ['INPUT', 'BUTTON'].includes(e.tagName) &&
      e.outerHTML.replace(/ data-compass-\w+="[^"]*"/g, '') === hit[0].outerHTML.replace(/ data-compass-\w+="[^"]*"/g, ''))) pick = hit.find(e => at.compareDocumentPosition(e) & 4) || null;
  if (pick) pick.setAttribute('data-compass-t', mark);
  return { n: hit.length, how, ok: !!pick, to: pick ? (pick.closest('a[href]') || {}).href || '' : '' };
}"""

FIRST_NAMED_JS = "([spec, i]) => {" + _PRELUDE + r"""
  const el = every('[data-compass-i="' + i + '"]')[0]; if (!el) return false;
  const nn = listed().filter(vis).filter(e => same(Object.assign({}, spec, {near: ''}), e, false));
  if (nn.length < 2 || oneAddress(leads(nn))) return false;
  const to = e => (e.closest('a') || {}).href || '';
  return nn[0] === el || (!!to(el) && to(nn[0]) === to(el));
}"""

# The box the cursor is in, if it still holds what was just typed: some boxes are drawn again, under another name.
FOCUSED_JS = """(value) => { let e = document.activeElement; while (e && e.shadowRoot && e.shadowRoot.activeElement) e = e.shadowRoot.activeElement; const low = s => (s || '').replace(/\\s+/g, ' ').trim().toLowerCase();
  return !!e && ['INPUT', 'TEXTAREA'].includes(e.tagName) && low(e.value) === low(value); }"""

# Some pages name a thing of their own "Map" (a map widget); the browser driver can then hand no list or object back.
MEND_JS = """() => { const own = k => /\\[native code\\]/.test(Function.prototype.toString.call(window[k] || Object)); let mended = false;
  const f = document.createElement('iframe'); f.style.display = 'none';
  for (const k of ['Map', 'Set', 'WeakMap', 'Array', 'Object']) if (!own(k)) {
    if (!f.isConnected) document.documentElement.appendChild(f);
    window[k] = f.contentWindow[k]; mended = true; }
  f.remove(); return mended; }"""
STATE_JS = "() => {" + _PRELUDE + " return [location.href, pageText(), boxes(), signs()]; }"

# The element as it is now (an earlier step in the same batch may have renamed it: "Cart, empty" -> "Cart, 1 item").
SPEC_JS = "(i) => {" + _PRELUDE + r"""
  const e = every('[data-compass-i="' + i + '"]')[0]; return e ? specOf(e) : null;
}"""

# What a table or a list of facts calls a value: "Rarity" in <dt>Rarity</dt><dd>Exotic</dd>, or in a row of two cells.
_LABEL = r"""
  const byId = (tr, x) => !!(tr && x && x.id && tr.contains(x));  // a row found by an id of its own: however many rows there are
  const word = t => low(t).replace(/\s*:$/, '');
  const pairOf = e => { for (let k = 0; e && e !== document.body && k < 5; k++, e = e.parentElement) {
      if (e.tagName === 'DD') { const d = e.previousElementSibling; return d && d.tagName === 'DT' ? [d, e] : null; }
      if (e.tagName === 'TD') { const c = [...e.parentElement.children]; return c.length === 2 && c[1] === e ? [c[0], e] : null; } }
    return null; };
  // The same made of plain blocks: two side by side, the first a short name. Only for a name the task asks for.
  const blockOf = e => { for (let k = 0; e && e !== document.body && k < 5; k++, e = e.parentElement) {
      const c = e.parentElement ? [...e.parentElement.children] : []; if (c.length !== 2 || c[1] !== e) continue;
      const t = word(c[0].innerText); if (t) return t.length <= 40 && /\p{L}{3}/u.test(t) && !/\d/.test(t) ? [c[0], e] : null; }
    return null; };
  const factOf = (e, block) => block ? blockOf(e) : pairOf(e);
  // Things to choose from ("Family: Asteraceae Fabaceae ..." in a filter): what one can pick here is no fact about anything.
  const choices = e => { const picks = [...e.querySelectorAll('a,button,select,input,[role=option],[role=checkbox],[role=radio]')].filter(x => x.tagName !== 'A' ||
      x.hasAttribute('aria-pressed') || x.hasAttribute('aria-selected') || x.search && x.origin === location.origin && x.pathname === location.pathname);
    return picks.length > 1; };
  // The name right before it in running text: "Order: <a>Boletales</a> - Family: <a>Boletaceae</a>".
  const leadOf = e => { for (let k = 0; e && e !== document.body && k < 3; k++, e = e.parentElement) {
      let p = e.previousSibling; while (p && !(p.nodeType === 3 ? norm(p.data) : p.nodeType === 1 && norm(p.textContent))) p = p.previousSibling;
      if (!p) continue; const t = p.nodeType === 3 ? p.data : p.textContent.length <= 60 ? p.textContent : '';
      const m = low(t).match(/(\p{L}[\p{L} ]{1,30}):$/u); return m ? m[1].trim() : ''; }
    return ''; };
  // The name over the column of a table that the cell is in.
  const headOf = e => { const td = e.closest && e.closest('td'), tr = td && td.parentElement, box = td && td.closest('table'); if (!box) return '';
    const at = (row, cell) => { let n = 0; for (const c of row.cells) { if (c === cell) return n; n += c.colSpan || 1; } return -1; };
    const head = [...box.rows].slice(0, Math.min(4, tr.rowIndex)).findLast(r => [...r.cells].filter(c => c.tagName === 'TH').length > 1); if (!head) return '';
    let k = at(tr, td); for (const c of head.cells) { k -= c.colSpan || 1; if (k < 0) return low(c.innerText); } return ''; };
  // how many of its kind stand in the same running text ("Directed by <a>..</a> and <a>..</a>"); 0: it stands in none
  const inText = e => { const p = e.parentElement; return p && [...p.childNodes].some(n => n.nodeType === 3 && /\p{L}/u.test(n.data)) ?
    [...p.children].filter(x => x.tagName === e.tagName && x.getClientRects().length).length : 0; };
  // The task's own words in another cell of the answer's row ("National Day" beside "Wednesday"): they say which row it is, and its number does not.
  const noMark = t => word(t).replace(/(?:\s*(?:\[\w{1,3}\]|\([^()]*\)|[*\u2020\u2021\u00a7\u00b9\u00b2\u00b3]))+$/, '');  // "National Day*", "Adult (18+)"
  const inCell = c => !c || (c.textContent || '').length > 200 || !vis(c) ? [] : [c, ...c.querySelectorAll('*')].map(x => noMark(x.innerText || '')).filter(t => t && t.length <= 60);
  const rowSays = (e, asked) => { let row = e.closest('tr,[role=row]'), up = 0; const own = low(e.innerText), tr = !!row;
    for (let p = e, k = 0; !row && p.parentElement && p !== document.body && k < 5; k++, p = p.parentElement)
      if (low(p.innerText) !== own && [...p.parentElement.children].some(x => x !== p && x.tagName === p.tagName)) row = p;
    if (!row || row === e || (row.innerText || '').length > 600) return null;
    for (let p = e; p !== row; p = p.parentElement) up++;
    const said = ' ' + asked.join(' ') + ' ', all = [];
    [...row.children].forEach((c, n) => { if (c.contains(e)) return;
      const t = inCell(c).find(t => { const w = t.match(/\p{L}{3,}/gu); return w && !/\d|^(?:first|second|third|last|next|top)$/.test(t) && said.includes(' ' + w.join(' ') + ' '); }); if (t) all.push([n, t]); });
    return all.length ? { up, tr, all } : null; };
  const noS = t => t.replace(/s$/, '');
  const stillSays = (e, says) => { let row = says.tr ? e.closest('tr,[role=row]') : e; for (let k = says.tr ? 0 : says.up; row && k > 0; k--) row = row.parentElement;
    return !!row && says.all.every(([n, t]) => inCell(row.children[n]).some(x => (' ' + x + ' ').includes(' ' + t + ' ') || noS(x) === noS(t))); };  // "City Marina" for "Marina", "Adults" for "Adult"
"""

# Where an answer sits in the page structure: a selector down to it, numbered where siblings repeat (the 2nd book).
ANSWER_EL_JS = "([answer, asked]) => {" + _PRELUDE + _LABEL + r"""
  const want = low(answer); if (!want) return null;
  const cands = [];
  for (const e of [document.body, ...roots()].flatMap(r => [...r.querySelectorAll('*')])) {
    if (!vis(e) || e.children.length > 3) continue;
    const t = low(e.innerText), ti = low(e.getAttribute('title'));
    if (t === want || t.replace(/^[^\p{L}\p{N}]+ | [^\p{L}\p{N}]+$/gu, '') === want) cands.push([e, 'text']); else if (ti === want) cands.push([e, 'title']);
    else if (['INPUT', 'TEXTAREA'].includes(e.tagName) && e.type !== 'password' && low(e.value) === want) cands.push([e, 'value']); }
  if (!cands.length) return null;
  // "Burst" is a tag at the top and also the "Class" the task asks for: the one under that name is the answer
  const wanted = t => (t.match(/\p{L}{4,}/gu) || []).some(w => asked.some(x => x.slice(0, 5) === w.slice(0, 5)));
  const named = cands.filter(([e, a]) => a === 'text' && ([pairOf(e), blockOf(e)].some(p => p && wanted(word(p[0].innerText))) || wanted(leadOf(e))));
  const [el, attr] = (named.length ? named : cands).reduce((a, b) => (a[0].contains(b[0]) ? b : a));
  const stable = c => c && !/\d|^(active|selected|hover|focus|open|show)$/i.test(c);  // a number in it is often an id
  const part = (e, nth) => { let x = e.tagName.toLowerCase();
    const cls = [...e.classList].filter(stable).slice(0, 2); if (cls.length) x += '.' + cls.map(c => CSS.escape(c)).join('.');
    const p = e.parentNode;
    if (nth && p && [...p.children].filter(c => c.tagName === e.tagName).length > 1) x += ':nth-child(' + ([...p.children].indexOf(e) + 1) + ')';
    return x; };
  const one = sel => { let f = []; try { f = inside(sel); } catch (err) { return false; } return f.length === 1 && f[0] === el; };
  // the way to the component it stands in, from the page down
  const way = e => { const out = []; for (; e; e = hostOf(e)) { const steps = []; for (let x = e; x && x !== document.body; x = x.parentElement) steps.unshift(part(x, true)); out.unshift(steps.join(' > ')); } return out.join(' >>> '); };
  const parts = [], seen = []; let e = el, root = '';
  while (e && e !== document.body && parts.length < 14) {
    if (e.id && stable(e.id)) { root = '#' + CSS.escape(e.id); break; }
    parts.unshift(part(e, true));
    const kin = [...e.parentNode.children].filter(x => x.tagName === e.tagName && x.getClientRects().length);
    seen.unshift([e.tagName.toLowerCase(), kin.indexOf(e)]); e = e.parentElement; }
  const sel = (hostOf(el) ? way(hostOf(el)) + ' >>> ' : '') + (root ? [root] : []).concat(parts).join(' > ');
  if (!one(sel)) return null;
  const out = { sel, attr }; const block = attr === 'text' && !pairOf(el) && !!blockOf(el) && wanted(word(blockOf(el)[0].innerText));
  const pair = attr === 'text' ? factOf(el, block) : null; const says_ = pair ? word(pair[0].innerText) : '';
  if (says_.length <= 40 && /\p{L}{2}/u.test(says_)) { out.label = says_; out.whole = low(pair[1].innerText) === want; if (block) out.block = true; }
  if (attr === 'text' && !out.label) { const lead = leadOf(el); if (lead && wanted(lead)) out.lead = lead; else if (inText(el) === 1) out.alone = true;
    const tr = el.closest && el.closest('tr'); const sec = tr && tr.parentElement;
    if (sec && !byId(tr, root && e) && /^(TBODY|TABLE)$/i.test(sec.tagName)) {
      const trs = [...sec.children].filter(x => x.tagName === 'TR' && x.getClientRects().length);
      if (trs.length >= 2) out.rows = trs.length; } }
  const over = headOf(el); if (over && over.length <= 60) out.col = over;  // also where the heading beside the table is its label
  if (seen.length && !hostOf(el) && (root || e === document.body)) out.seen = [root || 'body', seen];  // the same place, counting only what shows
  const prop = el.getAttribute('itemprop'); const bare = part(el, false);
  out.short = [prop && '[itemprop="' + CSS.escape(prop) + '"]', bare.includes('.') && bare].find(x => x && one(x)) || '';
  // The same words in several places, and nothing that sets this one apart (a name beside it, a class or an id that no
  // other has, a heading): what stands here on another page may be something else.
  const spots = cands.filter(([e, a]) => a === 'text' && !cands.some(([x]) => x !== e && e.contains(x)));
  const single = e => { const b = part(e, false); return b.includes('.') && document.querySelectorAll(b).length === 1; };
  const named_ = e => { const p = factOf(e, block); return !!p && word(p[0].innerText) === out.label; };  // the head of a table is over all of its rows
  const alone_ = () => { let n = 0; return !spots.some(([e]) => named_(e) && ++n > 1); };
  let own = !!out.short || !!out.label && alone_() || !!out.lead || /^H[1-3]$/.test(el.tagName);
  for (let e = el, k = 0; !own && e && k < 4 && low(e.innerText) === want; k++, e = e.parentElement) own = !!(e.id && stable(e.id)) || single(e);
  if (attr === 'text' && spots.length > 1 && !own) { out.many = spots.length; if (out.label) out.over = true; }
  const rowOf_ = attr === 'text' && rowSays(el, asked); if (rowOf_) out.says = rowOf_;
  return out;
}"""

# Is this text crossed out wherever the page shows it: the price before the sale?
STRUCK_JS = "(said) => {" + _PRELUDE + r""" const want = low(said); let struck = 0; if (!want) return false;
  const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = walk.nextNode(); n; n = walk.nextNode()) { if (!low(n.data).includes(want) || !n.parentElement.getClientRects().length) continue;
    let e = n.parentElement, off = false; for (let k = 0; e && k < 5 && !off; k++, e = e.parentElement) off = getComputedStyle(e).textDecorationLine.includes('line-through');
    if (!off) return false; struck++; }
  return struck > 0; }"""
# Does this stand under another name than ``col`` in every table that has it?
ELSEWHERE_JS = "([said, col]) => {" + _PRELUDE + _LABEL + r""" const over = [...document.querySelectorAll('td')].filter(e => low(e.innerText) === low(said) && vis(e)).map(headOf).filter(Boolean);
  return over.length > 0 && !over.includes(low(col)); }"""
# The row of a table in which ``line`` stands, as [the column's name, what the cell says], the answer's own cell first.
UNDER_JS = "([answer, line]) => {" + _PRELUDE + _LABEL + r""" const flat = t => low(t).replace(/\s+/g, ''); const bare = t => low(t).replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu, '');
  const cells = [...document.querySelectorAll('td')].filter(e => bare(e.innerText) === bare(answer) && vis(e) && headOf(e) && flat(e.parentElement.innerText).includes(flat(line)));
  if (cells.length !== 1) return [];
  return [cells[0], ...[...cells[0].parentElement.cells].filter(c => c !== cells[0] && vis(c))].map(c => [headOf(c), word(c.innerText).slice(0, 60)]); }"""
# The same row with the whole of each column: [heading, cell, every cell under that heading].
COLUMNS_JS = "([answer, line]) => {" + _PRELUDE + _LABEL + r""" const flat = t => low(t).replace(/\s+/g, ''); const bare = t => low(t).replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu, '');
  const said = [...document.querySelectorAll('td,th')].filter(e => bare(e.innerText) === bare(answer) && vis(e) && flat(e.parentElement.innerText).includes(flat(line)));
  const row = said.length && said.every(e => e.parentElement === said[0].parentElement) ? said[0].parentElement : null, table = row && row.closest('table');
  if (!table || [...table.querySelectorAll('[colspan],[rowspan]')].some(c => c.tagName === 'TD' && (c.colSpan > 1 || c.rowSpan > 1))) return [];
  const rows = [...table.rows].filter(r => r.cells.length === row.cells.length && vis(r) && [...r.cells].some(c => c.tagName === 'TD'));
  const heads = [...table.rows].filter(r => r.cells.length === row.cells.length && vis(r) && [...r.cells].every(c => c.tagName === 'TH'));  // a row of filters may stand under the headings
  return [...row.cells].map((c, i) => [heads.map(r => r.cells[i].querySelector('select,input') ? '' : norm(r.cells[i].innerText)).find(x => x && x.length <= 60) || headOf(c).slice(0, 60), norm(c.innerText).slice(0, 60), rows.map(r => norm(r.cells[i].innerText).slice(0, 60))]); }"""
# Does the page say this (all of these parts in one block) only in the cards of other things ("People also buy: Kettle, Stock: 4"), while its
# own heading is about one of ``things``? A card is a block under a heading that links elsewhere, without the page's own heading in it. A heading
# in a block of its own with more text, or in a cell of a table's row beside others, says nothing about what comes after that block.
OTHER_CARD_JS = "([parts, things]) => {" + _PRELUDE + r""" const has = e => parts.every(p => low(e.innerText).includes(low(p))), of = t => things.some(v => holds(t, v));
  if (!document.body || !has(document.body) || ![...document.querySelectorAll('h1')].some(h => of(h.innerText))) return false;
  const down = e => { const k = [...e.children].filter(has); return k.length ? k.flatMap(down) : [e]; };
  const card = e => { const past = []; for (let p = e; p && p !== document.body && p.tagName !== 'MAIN' && !p.querySelector('h1'); p = p.parentElement) {
      const h = [...p.querySelectorAll('h2,h3,h4,h5,h6')].filter(x => x.compareDocumentPosition(e) & Node.DOCUMENT_POSITION_FOLLOWING && !past.some(b => b.contains(x))).pop(); if (!h) continue;
      let c = h; while (c.parentElement !== p) c = c.parentElement;
      if (low(c.innerText).length > low(h.innerText).length + 40 || /^T(R|ABLE|BODY|HEAD)$/.test(c.tagName) && low(c.innerText) !== low(h.innerText)) { past.push(c); continue; }
      const a = h.closest('a[href]') || [...h.querySelectorAll('a[href]')].find(x => low(x.innerText).length * 2 >= low(h.innerText).length);
      return !!a && a.href.split('#')[0] !== location.href.split('#')[0] && !of(h.innerText); }
    return false; };
  return down(document.body).every(card); }"""
# What scripts wrote in the page lately, and when: a number may be running up to what it will be ("$1,320" on the way to "$1,471").
WRITES_JS = r"""if (document.body && !window.__compassWrote) { const wrote = window.__compassWrote = [];
  new MutationObserver(ms => { for (const m of ms.slice(-200)) for (const n of m.type === 'childList' ? m.addedNodes : [m.target]) { const t = (n.nodeType === 3 && n.parentElement || n).textContent || '';
      if (/\d/.test(t) && t.length <= 2000) wrote.push([performance.now(), t.toLowerCase().replace(/\s+/g, '')]); } wrote.splice(0, wrote.length - 200);
  }).observe(document.body, {childList: true, subtree: true, characterData: true}); }"""
# How many ms ago one was first seen to write this: a page may write the same number over and over, and it is at rest all the same.
WRITTEN_JS = r"""said => { const it = said.toLowerCase().replace(/\s+/g, ''), whole = t => { for (let i = t.indexOf(it); i >= 0; i = t.indexOf(it, i + 1))
    if (!(/^\d/.test(it) && /[\d.,]/.test(t[i - 1] || '')) && !(/\d$/.test(it) && /^[.,]?\d/.test(t.slice(i + it.length)))) return true; return false; };
  const at = (window.__compassWrote || []).find(w => whole(w[1])); return at ? performance.now() - at[0] : null; }"""
READ_EL_JS = "(spec) => {" + _PRELUDE + _LABEL + r""" const attr = spec.attr || 'text';
  const shown = e => !!e.getClientRects().length;
  const get = sel => { let f = []; try { f = inside(sel); } catch (e) { return null; } return f.length === 1 ? f[0] : null; };
  // a hidden element still has innerText: never read it
  const text = e => { if (!e || (attr !== 'value' && !shown(e))) return null;
    if (spec.label) { const pair = factOf(e, spec.block); if (!pair || word(pair[0].innerText) !== low(spec.label)) return null; }  // another fact stands here
    if (spec.lead ? leadOf(e) !== low(spec.lead) : spec.alone && inText(e) > 1) return null;
    if (spec.col && headOf(e) !== low(spec.col)) return null;  // another column stands here now
    if (spec.says && !stillSays(e, spec.says)) return null;  // only asked by ``in_its_row``
    if (spec.rows) { const tr = e.closest && e.closest('tr'); const sec = tr && tr.parentElement;
      if (!byId(tr, spec.sel && spec.sel.startsWith('#') && get(spec.sel.split(' > ')[0])) && (!sec || [...sec.children].filter(x => x.tagName === 'TR' && shown(x)).length !== spec.rows)) return null; }
    const v = norm(attr === 'title' ? e.getAttribute('title') : attr === 'value' ? e.value : e.innerText);
    return attr === 'text' ? whole(v, e) : v || null; };
  let a = text(get(spec.sel)), b = null;
  if (spec.seen) { let e = get(spec.seen[0]);
    for (const [tag, k] of spec.seen[1]) { if (!e) break; e = [...e.children].filter(x => x.tagName.toLowerCase() === tag && shown(x))[k] || null; }
    b = text(e); }
  if (a && b && a !== b) return null;  // "the first one shown" is not where it was: do not guess
  const c = a || b || (spec.short ? text(get(spec.short)) : null); if (c) return c;
  if (spec.label && !spec.block) {  // the same list of facts, one line further down: this page has a fact more or less
    const up = spec.sel.split(' > '); const k = up.findLastIndex(x => /^(dl|table)\b/.test(x)); const box = k >= 0 ? get(up.slice(0, k + 1).join(' > ')) : null;
    const got = new Set(box ? [...box.querySelectorAll('dd,td')].filter(e => { const p = shown(e) && pairOf(e); return p && word(p[0].innerText) === low(spec.label); }).map(text) : []);
    return got.size === 1 ? [...got][0] : null; }
  if (!spec.lead) return null;
  const got = new Set([...document.querySelectorAll('body *')].filter(e => leadOf(e) === low(spec.lead) && vis(e)).map(text));
  return got.size === 1 ? [...got][0] : null; }"""

READ_LABEL_JS = "([label, block]) => {" + _PRELUDE + _LABEL + r""" const got = new Set();
  if (block) { for (const e of document.querySelectorAll('body *')) { const v = e.nextElementSibling;
      if (!v || e.parentElement.children.length !== 2 || e.parentElement.children[0] !== e || (e.textContent || '').length > 80 ||
          !vis(e) || !vis(v) || word(e.innerText) !== low(label) || choices(v)) continue;
      got.add(whole(norm(v.innerText), v)); }
    return got.size === 1 ? [...got][0] : null; }
  for (const e of document.querySelectorAll('dt,th,td')) { if (!vis(e) || word(e.innerText) !== low(label)) continue;
    const v = e.nextElementSibling; if (!v || !vis(v)) continue; const pair = pairOf(v); if (!pair || pair[0] !== e || choices(v)) continue;
    if (v.tagName === 'DD' && v.nextElementSibling && v.nextElementSibling.tagName === 'DD') return null;  // more than one value
    got.add(whole(norm(v.innerText), v)); }
  return got.size === 1 ? [...got][0] : null; }"""

# The one value under a heading of a table with a single row of values ("Species | Personality" over "Cat | Snooty").
UNDER_HEAD_JS = "(label) => {" + _PRELUDE + _LABEL + r""" const got = new Set();
  for (const e of document.querySelectorAll('th')) { if (!vis(e) || word(e.innerText) !== low(label)) continue; const r = e.parentElement, v = r.nextElementSibling;
    if (!v || v.children.length !== r.children.length || r.children.length < 2 || [...r.children].some(x => x.tagName !== 'TH') || [...v.children].some(x => x.tagName !== 'TD')) continue;
    const below = v.nextElementSibling; if (below && below.children.length === r.children.length && [...below.children].every(x => x.tagName === 'TD')) return null;  // which row?
    const x = v.children[[...r.children].indexOf(e)]; if (vis(x) && norm(x.innerText)) got.add(whole(norm(x.innerText), x)); }
  return got.size === 1 ? [...got][0] : null; }"""

# An answer that stands in the same card or row as something the task names ("the price of the HP Roar"): the way from
# that name to the answer. Reading it back needs the name to be on the page, and every place that says it to agree.
_BESIDE = _LABEL + r"""
  // "Cramling, Pia" is Pia Cramling. Without the comma it may be something else ("Hotel Grand").
  const lastFirst = v => { const p = norm(v).split(' '); return p.length > 1 && p.length < 4 && p.every(x => /^[\p{L}.'\u2019-]+$/u.test(x)) ? [p[p.length - 1] + ', ' + p.slice(0, -1).join(' ')] : []; };
  // ``name``: the value is only part of what is written there ("{} World Series" for 1986)
  const written = test => { const out = []; for (const r of [document.body, ...roots()]) { const w = document.createTreeWalker(r, NodeFilter.SHOW_TEXT);
      while (w.nextNode() && out.length < 60) { const t = norm(w.currentNode.data), e = w.currentNode.parentElement;
        if (t && t.length <= 60 && e && !['SCRIPT', 'STYLE', 'OPTION'].includes(e.tagName) && test(t) && vis(e)) out.push([t, e]); } } return out; };
  const labels = (v, name) => { if (name) return written(t => low(t) === low(name.replace('{}', () => v))).map(x => x[1]);
    const as = [...new Set(alsoCalled(v).flatMap(x => plainAll(x)))]; return as.length ? as : lastFirst(v).flatMap(x => plainAll(x)); };
  const nameWith = (t, v) => { const i = low(t).indexOf(low(v)); return low(t).slice(0, i) + '{}' + low(t).slice(i + low(v).length); };
  const up = (e, k) => { while (e && k-- > 0) e = e.parentElement; return e; };
  const read = (v, b) => { const got = new Set(); for (const l of labels(v, b.name)) { const A = up(l, b.up); if (!A || A === document.documentElement) continue;
      let f = []; try { f = [...A.querySelectorAll(':scope > ' + b.rel)]; } catch (e) { continue; }
      const pair = b.label && f.length === 1 ? pairOf(f[0]) : null;
      if (b.label && !(pair && word(pair[0].innerText) === low(b.label))) continue;  // another fact stands there
      if (b.col && f.length === 1 && headOf(f[0]) !== low(b.col)) continue;  // another column stands there now
      if (b.says && f.length === 1 && !stillSays(f[0], b.says)) return null;  // only asked by ``in_its_row``
      if (f.length === 1 && vis(f[0]) && norm(f[0].innerText)) got.add(whole(norm(f[0].innerText), f[0])); }
    return got.size === 1 ? [...got][0] : null; };
"""
BESIDE_JS = "([answer, value, asked]) => {" + _PRELUDE + _BESIDE + r"""
  const ans = plainAll(answer); const exact = labels(value);
  const part = exact.length || norm(value).length < 2 ? [] : written(t => low(t) !== low(value) && holds(t, value) && !holds(t, answer)).filter(([t]) => /\p{L}{3}/u.test(low(t).replace(low(value), '')));
  for (const [t, l] of [...exact.map(e => ['', e]), ...part]) { let A = l, k = 0;
    while (A && A !== document.body && k < 8) { A = A.parentElement; k++; if (!A || (A.innerText || '').length > 1500) break;
      const here = ans.filter(x => A.contains(x)); if (!here.length) continue; if (here.length > 1) break;
      const parts = []; for (let e = here[0]; e !== A; e = e.parentElement) { let x = e.tagName.toLowerCase();
        const cls = [...e.classList].filter(c => !/\d|^(active|selected|hover|focus|open|show)$/i.test(c)).slice(0, 2);
        if (cls.length) x += '.' + cls.map(c => CSS.escape(c)).join('.');
        if ([...e.parentElement.children].filter(c => c.tagName === e.tagName).length > 1) x += ':nth-child(' + ([...e.parentElement.children].indexOf(e) + 1) + ')';
        parts.unshift(x); }
      const b = { up: k, rel: parts.join(' > ') }, over = headOf(here[0]); if (over && over.length <= 60) b.col = over;
      if (t) { b.name = nameWith(t, value);
        // which of the row's cells: the only one that looks so (the winner in bold), else the one under a heading that is asked for
        const plain = b.rel.replace(/:nth-child\(\d+\)/g, ''), alike = [...A.querySelectorAll(':scope > ' + plain)].filter(x => norm(x.innerText) && !x.contains(l) && !l.contains(x));
        if (alike.length === 1) b.rel = plain; else { const c = here[0].closest('td,th'), row = c && c.parentElement, n = row ? [...row.children].indexOf(c) : -1;
          const top = row && [...row.closest('table').rows].find(x => x.children.length === row.children.length); b.head = top && top !== row ? norm(top.children[n].innerText).slice(0, 60) : ''; } }
      if (low(read(value, b)) === low(answer)) { const says = rowSays(here[0], asked); return says ? {...b, says} : b; } break; } }
  return null;
}"""
# A cell known by what heads its row and its column: [cell, row's words, column's words] for every table, spans counted.
_CELLS = r"""
  const plain = s => norm(s).toLowerCase().replace(/[\u2019']/g, "'").replace(/[*\u2020:]+$/, '').trim();
  const has = (said, v) => alsoCalled(v).some(x => said.has(plain(x)));
  const cells = () => { const out = [];
    for (const t of every('table,[role=table],[role=grid]').filter(vis).slice(0, 40)) {
      const rows = [...t.querySelectorAll('tr,[role=row]')].filter(r => r.closest('table,[role=table],[role=grid]') === t).slice(0, 400), grid = rows.map(() => []);
      rows.forEach((r, y) => { let x = 0; for (const c of r.querySelectorAll('td,th,[role=cell],[role=gridcell],[role=columnheader],[role=rowheader]')) {
        if (c.closest('tr,[role=row]') !== r) continue; while (grid[y][x]) x++;
        const w = Math.min(c.colSpan || 1, 60), h = Math.min(c.rowSpan || 1, rows.length - y);
        for (let j = 0; j < h; j++) for (let i = 0; i < w; i++) grid[y + j][x + i] = c; x += w; } });
      const head = c => c && c.matches('th,[role=columnheader],[role=rowheader]');
      const heads = rows.map((r, y) => y === 0 || !!r.closest('thead') || grid[y].length > 1 && grid[y].every(head));
      grid.forEach((row, y) => { if (heads[y]) return; row.forEach((c, x) => { if (!x || !c || c === row[0] || row.indexOf(c) !== x) return;
        const over = new Set(grid.slice(0, y).filter((_, i) => heads[i]).map(g => g[x]).filter(Boolean).map(e => plain(e.innerText)));
        const left = new Set(row.slice(0, x).filter((e, i) => e !== c && (i === 0 || head(e))).map(e => plain(e.innerText)));
        out.push([c, left, over]); }); }); }
    return out; };
"""
CROSS_JS = "([answer, values]) => {" + _PRELUDE + _CELLS + """ const at = cells().filter(([c]) => plain(c.innerText) === plain(answer)), names = Object.keys(values);
  for (const [, left, over] of at) for (const r of names) for (const c of names) if (r !== c && has(left, values[r]) && has(over, values[c])) return {row: r, col: c};
  return null; }"""
READ_CROSS_JS = "([row, col]) => {" + _PRELUDE + _CELLS + """ const got = new Set(cells().filter(([c, left, over]) => has(left, row) && has(over, col) && vis(c)).map(([c]) => norm(c.innerText)));
  return got.size === 1 ? [...got][0] || null : null; }"""  # two tables that say two things: which one is meant is not known
# Whose answer is it? How far up from it the row or card is that says a value of the task, its words in any order, and what kind of element
# in there says it. "Results for Nigel Short" only repeats the search: it says nothing about what stands under it.
_WHOSE = r""" const wordsIn = x => low(x).normalize("NFD").replace(/\p{M}/gu, "").replace(/\u00f8/g, "o").replace(/\u0142/g, "l").replace(/\u0111/g, "d").replace(/\u00df/g, "ss").replace(/\u00e6/g, "ae").match(/[\p{L}\p{N}]+|(?<=[\p{L}\p{N}])\+/gu) || [];  // the "S24+" is no "S24"
  const get = sel => { let f = []; try { f = inside(sel); } catch (e) { return null; } return f.length === 1 ? f[0] : null; };
  const said_ = e => { if (!(e instanceof SVGElement)) return e.innerText; const w = document.createTreeWalker(e, 4), all = []; while (w.nextNode()) all.push(w.currentNode.data); return all.join(' '); };  // the title of a chart is drawn
  const saysAll = (e, v) => { const all = new Set(wordsIn(said_(e))); return wordsIn(v).every(w => all.has(w)); };
  const small = e => { const size = x => parseFloat(getComputedStyle(x).fontSize), svg = e.closest('svg'); return !!svg && [...svg.querySelectorAll('text')].some(t => !t.contains(e) && !e.contains(t) && size(t) >= size(e)); };  // one name in a legend: only the title of a drawing says whose it is
  const echo = e => small(e) || /\b(?:results?|search\w*|match\w*|found|showing|named|called|query)\b/i.test(said_(e)) && norm(said_(e)).length < 160;
  const kind = e => e.tagName + [...e.classList].filter(c => !/\d/.test(c)).map(c => '.' + c).join('');
  const road = (e, A) => { const p = []; for (; e && e !== A; e = e.parentElement) p.unshift([...e.parentElement.children].indexOf(e)); return p; };
  const walk = (A, p) => { for (const i of p) A = A && A.children[i]; return A; };
  const spots = (A, v) => { const own = [...A.children].filter(c => vis(c) && saysAll(c, v)); return own.length ? own.flatMap(c => spots(c, v)) : [A]; };
  const tight = x => low(x).replace(/\s+/g, '');
  const ownWords = (e, v) => { const own = new Set(wordsIn(v)); return wordsIn(said_(e)).filter(w => own.has(w)); };
  const exactOrder = (e, v) => ownWords(e, v).join(' ') === wordsIn(v).join(' ');
  const invForm = e => { const t = norm(said_(e)); return /,/.test(t) || /^\p{Lu}{2,}\b/u.test(t) && /\p{Ll}/u.test(t); };
  const only = (e, v, inv = true) => { const ew = wordsIn(said_(e)), vw = wordsIn(v);
    if (ew.join(' ') === vw.join(' ')) return true;
    return !!inv && invForm(e) && ew.length >= 2 && ew.slice().sort().join(' ') === vw.slice().sort().join(' '); };
  const together = (e, v) => { const ew = wordsIn(said_(e)), vw = wordsIn(v), n = vw.length, set = x => x.slice().sort().join(' ');  // "Cramling, Pia", and not a word here and a word there
    return ew.some((_, i) => set(ew.slice(i, i + n)) === set(vw)); };
  const more = (e, all) => { const own = new Set(all.flatMap(wordsIn)); return wordsIn(said_(e)).filter(w => !own.has(w)); };
  const titled = (v, inv = false) => every('h1').some(h => vis(h) && only(h, v, inv));  // the whole page is about it
  const isBefore = (a, b) => !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
"""
WHOSE_JS = "([el, values]) => {" + _PRELUDE + _WHOSE + """ const out = {}, all_ = Object.values(values), e = get(el.sel) || el.short && get(el.short); if (!e) return out;
  for (const [n, v] of Object.entries(values)) { if (!wordsIn(v).length) continue;
    for (let A = e, k = 0; A && A !== document.body && k <= 8 && (A.innerText || '').length <= 1500; A = A.parentElement, k++) { if (!saysAll(A, v)) continue;
      const all = spots(A, v), own = all.filter(x => !echo(x) && (exactOrder(x, v) || together(x, v))); if (!own.length) { out[n] = null; continue; }
      if (k > 4 && titled(v, true)) { out[n] = null; break; }
      const best = own.some(x => only(x, v)) ? own.filter(x => only(x, v)) : own, x = best.filter(x => isBefore(x, e)).pop() || best[0];  // the film "Whiplash", not its maker "Whiplash LLC"
      out[n] = { up: k, at: road(x, A), me: road(e, A), kind: kind(x), inv: !exactOrder(x, v), more: more(x, all_).slice(0, 20) }; break; }
    const h = out[n] === null && every('h1').find(h => vis(h) && only(h, v, true)); if (h) out[n] = { page: true, inv: !exactOrder(h, v) }; }
  return out; }"""
IS_ITS_JS = "([el, said, values, ups, row, codes]) => {" + _PRELUDE + _LABEL + _WHOSE + """ const all = Object.values(values), label = el && low(el.label || el.lead || ''); let at = row ? [] : [el && el.sel && get(el.sel), el && el.short && get(el.short)].filter(e => e && vis(e) && low(e.innerText).includes(low(said)));
  const down = e => { if (['SCRIPT', 'STYLE'].includes(e.tagName) || !tight(e.textContent).includes(tight(said))) return []; const under = [...e.children].flatMap(down); return under.length ? under : vis(e) ? [e] : []; };
  if (!at.length) at = down(document.body);
  if (!at.length) return row;  // cut short on the page, and read in full from elsewhere
  if (row) { const same = at.filter(e => tight(e.innerText) === tight(said)); if (same.length) at = same;  // not the 15 for a 1, nor the losses for the wins
    if (label) at = at.filter(e => [pairOf(e), blockOf(e)].some(p => p && word(p[0].innerText) === label) || leadOf(e) === label); }
  const its = (e, w, v) => { if (w.page) return titled(v, w.inv);
    let A = e, k = w.up; while (A && k-- > 0) A = A.parentElement; if (!A || !saysAll(A, v)) return false;
    // Where it stood when it was learned. If the answer stands elsewhere, in another row or table: the last heading over it, or the same name if no other of its kind comes between
    const at = walk(A, w.at), same = JSON.stringify(road(e, A)) === JSON.stringify(w.me);
    if (!same && row && !label) return false;  // "28 losses", "15 wins": nothing but its place says which of the two it is
    const near = same ? at : [...A.querySelectorAll(w.kind.split('.')[0])].filter(c => kind(c) === w.kind && isBefore(c, e)).pop(), x = near === at || /^(?:H[1-6]|CAPTION|TH|LEGEND|SUMMARY)\\b/.test(w.kind) ? near : null;
    if (!x || !saysAll(x, v) || echo(x)) return false;
    if (only(x, v, w.inv)) return true;
    if (!exactOrder(x, v) && !(w.inv && invForm(x))) return false;  // "George Paul" is not "Paul George"
    // The page is headed by the thing itself: "Buchanan, VA 24066" beside it is the town asked for, whatever its postcode is
    const headed = same && all.some(o => o !== v && titled(o));
    const post = headed && /,\\s*([A-Z]{2}) (\\d{5})\\s*$/.exec(norm(said_(x))) || [], sent = codes.includes(post[1]) ? [low(post[1]), post[2]] : [];
    if (more(x, all).some(m => !(w.more || []).includes(m) && !sent.includes(m))) return false;  // "iPhone 15 Pro", "Toy Story 3", "Daughter of Pia Cramling": another one
    // "GM Pia Cramling" while another one's name is as near to the one asked for, or nearer
    return ![...document.body.querySelectorAll(w.kind.split('.')[0])].some(y => y !== x && kind(y) === w.kind && low(y.textContent).length < 200 && saysAll(y, v) && vis(y) && more(y, all).length <= more(x, all).length && low(said_(y)) !== low(said_(x))); };
  return at[row ? "some" : "every"](e => Object.entries(ups).every(([n, w]) => its(e, w, values[n] || ''))); }"""
READ_BESIDE_JS = "([value, b]) => {" + _PRELUDE + _BESIDE + " return read(value, b); }"

# A checkbox or radio that cannot take a click itself: its own label draws something over it, or for it, with the real one off the page.
COVERED_JS = """(e) => { if (e.tagName !== 'INPUT' || !['checkbox', 'radio'].includes(e.type) || !(e.labels || []).length) return false;
  const away = e.getBoundingClientRect(), a = e.labels[0].querySelector('a[href]');
  if (away.right + scrollX < 0 || away.bottom + scrollY < 0) return e.labels[0].getClientRects().length > 0 && !(a && a.innerText.trim() === e.labels[0].innerText.trim());
  if (!e.closest('label')) return false;
  e.scrollIntoView({ block: 'nearest', inline: 'nearest' }); const r = e.getBoundingClientRect();
  const top = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
  return !!top && top !== e && e.closest('label').contains(top); }"""
ITS_LABEL = "e => e.closest('label') || e.labels[0]"

# What lies over an element and stays there: the words of the fixed or sticky box on top of its middle.
OVER_JS = """(e) => { const r = e.getBoundingClientRect(); let t = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
  if (!t || e.contains(t) || t.contains(e)) return '';
  while (t && t !== document.body && !t.shadowRoot && !['fixed', 'sticky'].includes(getComputedStyle(t).position)) t = t.parentElement;
  if (!t || t === document.body) return '';
  const say = x => (x.innerText || (x.shadowRoot ? [...x.shadowRoot.children].map(c => c.innerText || '').join(' ').trim() : '') || x.getAttribute('aria-label') || x.getAttribute('title') || '').replace(/\\s+/g, ' ').trim();
  let text = say(t);
  if (!text) {
    const dlg = [...document.querySelectorAll('dialog[open],[role=dialog],[role=alertdialog],[aria-modal=true]')].find(x => {
      if (x.contains(e)) return false; const b = x.getBoundingClientRect(), st = getComputedStyle(x);
      return b.width > 0 && b.height > 0 && st.visibility !== 'hidden' && st.display !== 'none' && say(x);
    });
    if (dlg) text = say(dlg);
  }
  return text.slice(0, 90) || 'a box'; }"""
NAMELESS, LOADS_MS = "a box", 5000  # one that says nothing is as a rule there while the page loads, and goes by itself


def _covered(over: str) -> str:
    return "covered by a box that says nothing: `wait`, press Escape, or use another control" if over == NAMELESS else f"covered by {over!r}: close that first"


# The empty layer that some cookie notices leave over the whole page once they are answered: it takes no more clicks. Not while
# any box is open, and never a layer that says something.
VEIL_JS = """(e) => { const r = e.getBoundingClientRect(), t = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
  const seen = x => { const q = x.getBoundingClientRect(); return q.width > 0 && q.height > 0 && getComputedStyle(x).visibility !== 'hidden'; };
  if (!t || e.contains(t) || t.contains(e) || (t.innerText || '').trim() || t.shadowRoot || ['aria-label', 'aria-labelledby', 'title', 'role'].some(a => t.getAttribute(a)) || !/cookie|consent|gdpr/i.test(t.id + ' ' + t.className) || [...t.querySelectorAll('*')].some(seen)) return false;
  const b = t.getBoundingClientRect(); if (getComputedStyle(t).position !== 'fixed' || b.width < innerWidth * .95 || b.height < innerHeight * .95) return false;
  if ([...document.querySelectorAll('dialog[open],[role=dialog],[role=alertdialog],[aria-modal=true],iframe')].some(x => seen(x) && getComputedStyle(x).position === 'fixed')) return false;
  t.style.pointerEvents = 'none'; return true; }"""

# The button that closes the cookie notice (or the call to subscribe) lying over an element, numbered so it can be clicked:
# first one that refuses, then one that only closes, then one that accepts. Any other box over the page is not touched.
WAY_OUT_JS = "(e, i) => {" + _PRELUDE + r"""
  const r = e.getBoundingClientRect(); let t = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
  if (!t || e.contains(t) || t.contains(e)) return null;
  while (t && t !== document.body && !t.shadowRoot && !['fixed', 'sticky'].includes(getComputedStyle(t).position)) t = t.parentElement;
  if (!t || t === document.body) return null;
  // the words may stand in a box of their own beside the grey layer that covers the page
  const own = [...document.querySelectorAll('dialog[open],[role=dialog],[role=alertdialog],[aria-modal=true]')].filter(x => vis(x) && !x.contains(e));
  const no = /^(?:(?:reject|decline|deny|refuse)(?: (?:all|optional|non-essential|additional|cookies|and close|all cookies|optional cookies))*|disagree|do not consent|(?:accept |allow |use )?(?:only )?(?:strictly )?(?:necessary|essential)(?: cookies)?(?: only)?)$/;
  const shut = /^(?:(?:close|dismiss)(?: (?:this|the|dialog|form|sign.?in|log.?in|sign.?up|information|info|offer|popup|pop-up|banner|notice|message|window|modal))*\.?|no,? thanks|not now|maybe later|[\u00d7\u2715\u2716x])$/;
  const yes = /^(?:(?:i )?(?:accept|allow|agree|consent)(?: (?:all|cookies|all cookies|and close|& close|and continue|& continue))*|got it!?|ok(?:ay)?|i understand|continue with recommended cookies)$/;
  for (const b of [t, ...own]) {
    const inside = b.shadowRoot || b; const say = low(b.shadowRoot ? [...inside.children].map(x => x.innerText || '').join(' ') : b.innerText);
    const ways = /\b(?:cookies?|gdpr|your privacy|personal data|consent)\b/.test(say) ? [no, shut, yes] : /\b(?:newsletter|mailing list|(?:sign|log) ?(?:in|up) (?:to|and|or|for) (?:save|get|unlock|see|enjoy|access|receive)|download (?:the|our) app|get the app)\b/.test(say) ? [shut] : [];
    const can = ways.length ? [...inside.querySelectorAll('button,a,input[type=button],input[type=submit],[role=button]')].filter(x => vis(x) && !x.disabled &&
      !(x.tagName === 'A' && /^https?:/.test(x.href) && x.href.split('#')[0] !== location.href.split('#')[0])) : [];
    for (const way of ways) { const x = can.find(x => way.test(low(nameOf(x))) || way.test(low(x.innerText))); if (!x) continue;
      x.setAttribute('data-compass-i', String(i)); return Object.assign({ i }, specOf(x)); } }
  return null; }"""

# A real button that lies under something else of the page, which is not a window asking for an answer first.
KEYED_JS = """(e) => { if (!(e.tagName === 'BUTTON' || e.tagName === 'INPUT' && ['submit', 'button'].includes(e.type)) || e.disabled) return false;
  const r = e.getBoundingClientRect(); const t = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
  return !document.querySelector('dialog[open],[aria-modal=true]') && !(t && t.closest('[role=dialog],[role=alertdialog],[role=listbox]')); }"""

# In a list that takes several: what this run chose there before, which a further choice adds to (the first one replaces
# what was preset, as a click does). Then every option's text and value.
CHOICES_JS = """e => { const all = [...(e.options || [])], again = e.multiple && e._compassChose; e._compassChose = true;
  return [again ? all.flatMap((o, n) => o.selected ? [n] : []) : [], all.map(o => [o.label, o.value])]; }"""

# A box or a button that nothing can be typed into: a date for it is picked in the calendar it opens.
NO_TYPING_JS = """e => !e.isContentEditable && (!['INPUT', 'TEXTAREA'].includes(e.tagName) || e.readOnly || ['button', 'submit'].includes(e.type)) &&
  e.tagName !== 'SELECT' && !e.disabled"""
# A search box that offers names while one types asks for them a moment after the last key (0.3 s in jQuery's), and some know what a button beside
# it should look for only then: wait until the offers are there, at the most 0.4 s. No other box waits.
FIELD_JS = """e => [e.tagName === 'INPUT' ? e.type : '', !e.list && e.getAttribute('aria-autocomplete') !== 'none' && (e.getAttribute('role') === 'combobox' ||
  /list|both/.test(e.getAttribute('aria-autocomplete') || '') || /(?<!no-?)(?:autocomplete|typeahead|autosuggest)/i.test(e.className))]"""
OFFERS_JS = """async ms => {
  const its = (document.activeElement?.getAttribute('aria-controls') || document.activeElement?.getAttribute('aria-owns') || '').split(' ').map(x => document.getElementById(x));
  const seen = () => [...its, ...document.querySelectorAll('[role=option],.ui-autocomplete li,.tt-suggestion,.autocomplete-suggestion')].some(x => x?.getClientRects().length && x.innerText?.trim());
  for (const end = performance.now() + ms; performance.now() < end && !seen() && document.activeElement !== document.body;) await new Promise(r => setTimeout(r, 25)); }"""
# The box with the cursor holds ``value``, and under it stands a list that offers other things only: what was there before the typing.
STALE_JS = "(value) => {" + _PRELUDE + r"""let e = document.activeElement; while (e && e.shadowRoot && e.shadowRoot.activeElement) e = e.shadowRoot.activeElement;
  if (!e || !/^(INPUT|TEXTAREA)$/.test(e.tagName) || low(e.value) !== low(value) || !(e.getAttribute('role') === 'combobox' || /list|both/.test(e.getAttribute('aria-autocomplete') || '')) ||
    e.getAttribute('aria-expanded') === 'false') return false;
  const own = document.getElementById((e.getAttribute('aria-controls') || e.getAttribute('aria-owns') || '').split(' ')[0]); const items = b => [...b.querySelectorAll('[role=option],[role=menuitem]')].filter(vis);
  let offers = own ? items(own) : []; for (let b = above(e), k = 0; !offers.length && b && k < 5; k++, b = above(b)) offers = items(b);
  const word = (low(value).match(/[\p{L}\p{N}]+/u) || [''])[0].slice(0, 5);
  return offers.length > 0 && word.length > 1 && !offers.some(o => low(o.innerText + ' ' + (o.getAttribute('aria-label') || '')).includes(word)); }"""
# Before a step: from now on, note messages that may be gone before the page is read, and what is copied. The clipboard of
# this computer is left alone.
# Asks again for the images that were not loaded while nobody was looking.
LOAD_IMAGES_JS = """() => { for (const i of document.images) if (!i.naturalWidth && (i.currentSrc || i.src)) { i.loading = 'eager';
  if (i.srcset) i.srcset = i.srcset; i.src = i.src; }
  const backs = [...document.querySelectorAll('*')].slice(0, 20000).filter(e => getComputedStyle(e).backgroundImage.includes('url(')).map(e => [e, e.style.backgroundImage]);
  for (const [e] of backs) e.style.backgroundImage = 'none';
  document.body && document.body.offsetWidth; for (const [e, was] of backs) e.style.backgroundImage = was; }"""

WATCH_JS = r"""() => { if (!document.body) return; const till = Date.now() + 6000; if (window.__compassSeen) { window.__compassSeen.till = till; return; }
  const seen = window.__compassSeen = {said: new Map(), copied: '', till}; const norm = t => (t || '').replace(/\s+/g, ' ').trim();
  const near = (e, test) => { for (let b = e, k = 0; b && b !== document.body && k < 4; k++, b = b.parentElement) if (test(b)) return true; return false; };
  const firm = e => near(e, b => /^(status|alert)$/.test(b.getAttribute('role') || '') || /toast|snack-?bar|notif|flash|alert|growl|noty/i.test((b.getAttribute('class') || '') + ' ' + b.id));
  const speaks = e => near(e, b => /^(polite|assertive)$/.test(b.getAttribute('aria-live') || '') || /message/i.test((b.getAttribute('class') || '') + ' ' + b.id));
  const floats = e => { for (let b = e, k = 0; b && b !== document.body && k < 3; k++, b = b.parentElement) if (getComputedStyle(b).position === 'fixed') return true; return false; };
  const note = e => { if (!e || !e.isConnected || !e.getClientRects().length) return; const t = norm(e.innerText); if (t.length < 3 || t.length > 200 || /^(loading|please wait|searching|saving)\b.{0,12}$/i.test(t)) return;
    const sure = firm(e); if (sure || speaks(e) || e.parentElement === document.body || floats(e)) { seen.said.delete(e); seen.said.set(e, [t, sure]); } };
  new MutationObserver(ms => { if (Date.now() > seen.till) return; const at = new Set(); for (const m of ms) { if (m.type === 'childList') for (const n of m.addedNodes) at.add(n.nodeType === 1 ? n : m.target); else at.add(m.type === 'characterData' ? m.target.parentElement : m.target); if (at.size > 60) return; }
    at.forEach(e => { if (e && e.nodeType === 1 && (e.textContent || '').length <= 400) note(e); }); })
    .observe(document.body, {childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ['class', 'style', 'hidden']});
  const kept = t => { seen.copied = norm(String(t)).slice(0, 500); };
  document.addEventListener('copy', e => { const a = document.activeElement, picked = a && 'selectionStart' in a && a.selectionStart !== null ? a.value.slice(a.selectionStart, a.selectionEnd) : ''; const t = picked || String(getSelection());
    setTimeout(() => kept((e.clipboardData && e.clipboardData.getData('text/plain')) || t)); kept(t); }, true);
  try { const c = navigator.clipboard; if (c) { c.writeText = t => { kept(t); return Promise.resolve(); };
    c.write = async items => { for (const i of items) if (i.types.includes('text/plain')) kept(await (await i.getType('text/plain')).text()); }; } } catch (err) {} }"""
# A code asked for one figure (or four) at a time: how many boxes from this one on take it together.
ROW_JS = r"""(e, long) => { const most = x => x.tagName === 'INPUT' ? x.maxLength : -1, n = most(e); if (n < 1 || long <= n) return 0;
  const all = [...(e.closest('form,fieldset,[role=group]') || e.parentElement.parentElement || document).querySelectorAll('input')].filter(x => x.getClientRects().length); let k = 0;
  for (let i = all.indexOf(e); i >= 0 && i < all.length && most(all[i]) === n && k * n < long; i++) k++; return k * n >= long ? k : 0; }"""
# Did a text box not take what was put into it, whole and at once? Its own marks, as in "$12,500", do not count.
REFUSED_JS = r"""(e, typed) => { const bare = t => (t || '').toLowerCase().replace(/[^\p{L}\p{N}]+/gu, '');
  return e.tagName === 'INPUT' && /^(text|tel|)$/.test(e.type) && !!bare(typed) && !bare(e.value).includes(bare(typed)) && !(e.maxLength > 0 && e.maxLength < typed.length); }"""
PARTS_JS = "e => {" + _PRELUDE + """every('[data-compass-part]').forEach(x => x.removeAttribute('data-compass-part'));
  return partsOf(e).map(([x, is], n) => { x.setAttribute('data-compass-part', String(n)); const now = x.getAttribute('aria-valuenow'); return [is, now === null ? null : +now]; }); }"""
SLIDER_JS = "e => e.getAttribute('role') === 'slider' && e.tagName !== 'INPUT'"

# Does a link open a new tab, and is it one to a file?
LEADS_JS = """(e) => { const a = e.closest('a[href]'); if (!a) return [false, false];
  return [!!a.href && !['', '_self', '_top', '_parent'].includes(a.target), a.hasAttribute('download') ||
    /\\.(?:pdf|csv|tsv|xlsx?|docx?|zip|ics)$/i.test(a.pathname || '')]; }"""

VALUE_JS = "(sel) => {" + DEEP_JS + """ const e = document.querySelector(sel) || allDeep(document, sel)[0]; if (!e) return null;
  if (e.tagName.toLowerCase() === 'select' && e.multiple) return [[...e.selectedOptions].map(o => o.label).join('\\n'), [...e.selectedOptions].map(o => o.value).join('\\n')];
  if (e.tagName.toLowerCase() === 'select') { const o = e.selectedOptions[0]; return [o ? o.label : '', e.value]; }
  if (e.type === 'checkbox' || e.type === 'radio') return [String(!!e.checked), ''];
  if (e.getAttribute('aria-checked') !== null) return [String(e.getAttribute('aria-checked') === 'true'), ''];
  if (e.getAttribute('role') === 'slider' && e.tagName !== 'INPUT') return [e.getAttribute('aria-valuenow') || '', ''];
  return [e.isContentEditable ? e.innerText : (e.value || ''), e.tagName === 'INPUT' ? e.type : '']; }"""


# ---- small helpers -----------------------------------------------------------------------------------------------

def _low(s: Any) -> str:
    return squash(str(s or "")).casefold()


def _mask(s: Any) -> str:
    return re.sub(r"\d{1,3}(?:,\d{3})+|\d+", "#", _low(s))


def _lines(text: str) -> list[str]:
    return [squash(x) for x in str(text or "").split("\n") if squash(x)]


def _own_marks(shown: str, typed: str) -> bool:
    """Is it what was typed, with the box's own marks put in: "(202) 555-0143", "+1 202 555 0143", "$12,500"?"""
    a, b = (re.sub(r"[\W_]+", "", _low(x)) for x in (shown, typed))
    return bool(b) and (a == b or a.isdigit() and b.isdigit() and int(a) == int(b) or len(b) > 6 and a.endswith(b) and len(a) - len(b) < 4)


def _year_to_year(x: Any) -> str:
    """"2025/26" and "2025-2026" as "2025/26": a tax year, a season."""
    m = re.fullmatch(r"(20\d\d) ?[/\u2013-] ?(?:20)?(\d\d)", _low(x))
    return f"{m[1]}/{m[2]}" if m and int(m[2]) == int(m[1][2:]) + 1 else ""


def is_code(value: Any, texts: list[str]) -> bool:
    """"25/26" is a year in a list of years only ("2025/26"), else a code."""
    return bool(_year_to_year(f"20{value}")) and not all(_year_to_year(x.strip()[:7]) for x in texts)


def same_option(a: Any, b: Any, months: bool = False) -> bool:
    """"Yard" for "Yards", "extra large" for "Extra Large", "25/26" for "2025/26", and where the list has the ``months``, "M\u00e4rz" for "March"."""
    one = lambda x: re.sub(r"(?<=[a-z]{3})s\b", "", _low(x))  # noqa: E731
    plain = lambda x: "".join(c for c in unicodedata.normalize("NFKD", one(x)) if not unicodedata.combining(c))  # noqa: E731
    return bool(_low(a)) and (one(a) == one(b) or bool(plain(a)) and plain(a) == plain(b) or bool(year := _year_to_year(a)) and year in (_year_to_year(b), _year_to_year(f"20{b}")) or months and same_month(a, b))


DISMISS = re.compile(r"^(?:close|dismiss|consent|got it|no,? thanks|not now|skip)\b|^accept (?:and|&) (?:continue|close)$|"
                     r"^continue with(?:out)? \b.*\bcookies\b|\b(?:close ad|accept|allow|reject|decline)\b.*"
                     r"(?:\b(?:cookies?|all)\b|\b(?:necessary|essential|optional)(?: only)?$)|^close ad\b|^(?:do not|don['\u2019]t) (?:consent|accept)\b", re.I)  # closing a banner: no choice of the task's


_PLAIN = frozenset("the and for with from that this its tell what which into page open site search find look report give gives then there "
                   "called exactly named name one all are you out how many much has have after under list number".split())


def rank_of(head: str, cell: str, column: list[str]) -> str:
    """"Latitude = 1.05, the highest of 18 rows here". "" unless every cell of the column is one number, or one day with its year, written alike."""
    def number(x: str) -> float | None:
        m = re.fullmatch(r"([^\d+\-.,]*)([-+]?\d{1,3}(?:,\d{3})+(?:\.\d+)?|[-+]?\d+(?:\.\d+)?)([^\d]*)", x.replace("\u2212", "-"))
        units.add((squash(m[1]), squash(m[3])) if m else ("", ""))
        return float(m[2].replace(",", "")) if m else None

    def day(x: str) -> int | None:
        return d.toordinal() if re.search(r"(?<!\d)\d{4}(?!\d)", x) and (d := when(x)) else None
    for read, low, high in ((number, "lowest", "highest"), (day, "earliest", "latest")):
        units: set[tuple[str, str]] = set()
        own, every = read(cell), [read(x) for x in column]
        if own is None or None in every or len(every) < 3 or len(units) > 1 or len(set(every)) < 2:
            continue
        up, down, same = sum(x > own for x in every), sum(x < own for x in every), every.count(own) - 1
        nth, end = (up, high) if up <= down else (down, low)
        place = "the" if not nth else f"the {nth + 1}{'th' if 10 <= (nth + 1) % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get((nth + 1) % 10, 'th')}"
        return f"{head} = {cell}, {place} {end} of {len(every)} rows here" + (f" ({same} more with the same)" if same > 0 else "")
    return ""


def task_words(task: str) -> list[str]:
    """The words that say what a task is about, without its addresses and the words every task has."""
    words = re.findall(r"[^\W_]{3,}", _low(re.sub(r"https?://\S+", " ", task)))
    return [w for w in dict.fromkeys(words) if w not in _PLAIN][:20]


_TRACKED = re.compile(r"(?<=[?&])(?:_gl|_ga(?:_\w+)?|utm_\w+|gclid|gclsrc|dclid|gbraid|wbraid|fbclid|msclkid|yclid|srsltid|mc_[ce]id|_hsenc|_hsmi)=[^&#\s\"']*&?")


def untracked(text: str) -> str:
    """Addresses without what only says by which link somebody came (``_gl=1*1ghextv*...``, ``utm_source=...``): another on each visit, the same page."""
    return re.sub(r"[?&]+(?=[#\s\"']|$)", "", cut) if (cut := _TRACKED.sub("", text)) != text else text


def _path_key(url: str) -> str:
    """Address without scheme, host, fragment; the query is kept (it is often the state)."""
    p = urlsplit(untracked(url or ""))
    return (p.path or "/").rstrip("/") + (("?" + p.query) if p.query else "")


_PLACE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]{0,39})(:\w+)?\}")


def is_id(name: str, value: str) -> bool:
    """Is this part of an address the site's own number for one thing ("id=4325")?"""
    return bool(re.search(r"(?:^|[_-])(?:id|[pugc]id|sku|key|ref|no|nr|num|code)$|[a-z]Id$", name, re.I if len(name) < 4 else 0) and re.search(r"\d", value)
                or re.fullmatch(r"(?=\w*\d)[0-9a-f-]{8,}|\d{5,}", value, re.I))


_NUMBER = re.compile(r"(?=\w*\d)[0-9a-f-]{8,}|[A-Za-z]{0,3}\d{3,}|(?=[A-Z]*\d)[A-Z0-9]{8,12}")  # 00502851, tt0111161, B08N5WRWNW


def by_number(start: str, params: dict[str, str], head: str) -> str:
    """The address of a page that is about one value of the task but has only the site's own number for it ("/company/00502851"),
    with a gap that nothing can fill but another address the client gives: ``/company/{company:id}``."""
    at = urlsplit(start)
    parts, about = at.path.split("/"), [n for n, v in params.items() if re.search(r"[^\W\d_]{3}", str(v)) and value_in(head, {n: v})]
    nth = [i for i, p in enumerate(parts) if _NUMBER.fullmatch(p)]
    if "{" in at.path + at.query or len(about) != 1 or len(nth) != 1:
        return start
    parts[nth[0]] = "{" + about[0] + ":id}"
    return urlunsplit(at._replace(path="/".join(parts)))


_VERSUS = re.compile(r"(?<![^\W_])(?:vs|versus|compar(?:e|ed|ing|ison)|differences? between)(?![^\W_])")
_ANOTHER = re.compile(r"[ ,:-]{1,3}(?:\d+|[ivx]{1,4}|jr|sr|junior|senior|(?:vol|volume|part|book|season)[ .]*(?:\d+|[ivx]+|one|two|three)|pro|plus|max|mini|ultra|lite|xl)(?![^\W_])")


def names_page(value: str, head: str) -> bool:
    """Does a page's title or heading have every word of ``value`` in it: "Dash 8-400" in "DHC-8-400 Dash 8 DH8D"?"""
    words = re.findall(r"[^\W_]+", _low(value))
    if not words or _VERSUS.search(_low(head)) and not _VERSUS.search(_low(value)):
        return False  # "Lentils vs Quinoa" is about neither
    after = [_low(head)[m.end():] for m in re.finditer(r"(?<![^\W_])" + r"[\W_]+".join(map(re.escape, words)) + r"(?![^\W_])", _low(head))]
    if after and all(_ANOTHER.match(x) for x in after):
        return False  # "Golden Hours 2" for "Golden Hours"
    return set(words) <= set(re.findall(r"[^\W_]+", _low(head)))


def is_title(value: str, head: str) -> bool:
    """Is ``value`` all that a heading says, or a part of the title between its bars: "Dune", never "Dune Messiah" or "Dune and Arrakis"?"""
    words = lambda x: re.findall(r"[^\W_]+", _low(x))  # noqa: E731
    return bool(words(value)) and any(words(x) == words(value) for x in re.split(r"\n|\s[|\u2013\u2014\u00b7-]\s", head))


def whole_in(value: str, path: str) -> bool:
    """Does an address have ``value`` as a part of its own: Ernest Bramah in "/golden-hours-by-ernest-bramah/", not in "...-bramah-jr/"?"""
    v = _clean(value)
    return len(v) > 3 and bool(re.search(rf"(?:/|-(?:by|and|with|in|of|from)-){re.escape(v)}(?:$|[/.]|-(?:by|and|with|in|of|from)-)", path.lower()))


def own_page(skill: dict) -> bool:
    """Does a route start on the page of the thing itself, at an address with more in it than the task says
    ("/paintings/jan-van-eyck-{painting:slug}", "?cpu={cpu}&id=4325")? Only the client can tell the address of another one's."""
    at = urlsplit(skill.get("start_url") or "")
    return ":id}" in at.path or any("{" in p and re.search(r"[^\W\d_]{2}|\d{3}", re.sub(r"\{[^{}]*\}|\.(?:html?|php|aspx?|jsp)$", "", p)) for p in at.path.split("/")) or (
        "{" in at.path + at.query and any("{" not in v and is_id(k, v) for k, v in parse_qsl(at.query)))


_CODE = re.compile(r"[A-Z]{2,3}|[a-z]{2}")  # ?q={town}&country=GB


def same_kind(saved: str, url: str) -> bool:
    """Is ``url`` the page of another thing of the kind a saved route starts on: ``/dog-breeds/{breed:slug}/`` and ``/dog-breeds/samoyed/``?"""
    a, b = urlsplit(saved), urlsplit(url)
    x, y = a.path.strip("/").split("/"), b.path.strip("/").split("/")
    q, r = parse_qsl(a.query, keep_blank_values=True), parse_qsl(b.query, keep_blank_values=True)
    return ("{" in a.path or own_page({"start_url": saved})) and site_of(saved) == site_of(url) and len(x) == len(y) and all(
        _NUMBER.fullmatch(t) if ":id}" in p else "{" in p or p.lower() == t.lower() for p, t in zip(x, y)) and len(q) == len(r) and all(
        k == m and ("{" in v or is_id(k, v) or v == w or "{" in a.query and _CODE.fullmatch(v) and _CODE.fullmatch(w)) for (k, v), (m, w) in zip(q, r))


def _slug(v: str) -> str:
    return str(v).lower().replace(" ", "-")


def _clean(v: str) -> str:
    """"Kai Lung's Golden Hours" as most sites write it in an address: kai-lungs-golden-hours."""
    return re.sub(r"[^a-z0-9]+", "-", re.sub(r"['\u2019]", "", str(v).lower())).strip("-")


def _strip_edge_punct(token: str) -> str:
    """Strip wrapping delimiters/trailing punctuation without corrupting leading decimals like '.125'."""
    return token.lstrip("()[]{}\"' ,;:").rstrip("()[]{}\"'.,;:")


# What a gap can ask for of its value besides the whole of it: "96" is typed for "U-96", "Kane" for "Harry Kane".
AMOUNT = re.compile(r"\d+(?:[.,]\d+)? ?[^\W\d_]{1,5}")  # with its unit
_PARTS: dict[str, Callable[[str], str]] = {
    "slug": _slug,
    "clean": _clean,
    "id": lambda v: "",  # the site's own number for it: only an address the client gives has another one's
    "dashed": lambda v: v.strip().replace(" ", "-"),  # /summary/Esox-lucius.html
    "under": lambda v: v.strip().lower().replace(" ", "_"),  # /oneplus_6t-9350.php
    "digits": lambda v: (re.fullmatch(r"(?:[^\W\d_]{1,5}[-\u2010\u2011 ]?)?(\d+)", v.strip()) or ("", ""))[1],  # a code or bare id; never "5.5 years"
    # "#2a9d8f" -> "2a9d8f", "$250" -> "250", "20%" -> "20"
    "plain": lambda v: v.strip()[1:] if len(v.strip()) > 2 and v.strip()[:1] in "#$\u00a3\u20ac\u00a5" else v.strip()[:-1].rstrip() if re.fullmatch(r"\d[\d.,]* ?[%$\u00a3\u20ac\u00a5]", v.strip()) else "",
    "surname": lambda v: ", ".join(reversed(v.rsplit(" ", 1))) if " " in v.strip() else "",  # "Ball, Albert" for "Albert Ball"
    "one": lambda v: re.sub(r"(?<=ch|sh|ss)es$|(?<=x)es$|(?<=[^s])s$", "", v.strip()) if re.fullmatch(r"[^\W\d_]{4,}", v.strip()) else "",  # the "furlong" box for "7 furlongs"
    "initial": lambda v: v.strip()[:1],  # "S" in an index of letters, for "Sphynx"
    "last": lambda v: _strip_edge_punct((v.split() or [""])[-1]),
    "first": lambda v: _strip_edge_punct((v.split() or [""])[0]),
    # "boschloo_exact" of "scipy.stats.boschloo_exact", "lstat" of "os/lstat": not the "com" or "pdf" of an address
    "end": lambda v: m[1] if (m := re.fullmatch(r"(?:[A-Za-z_][\w-]*(?:\.|::|/|#))+([A-Za-z_][\w-]{3,})", v.strip())) else "",
    "count": counted,  # "82" for "82 kg"
    "joined": lambda v: v.replace(" ", "") if AMOUNT.fullmatch(v.strip()) else "",  # the "10km" of a list, for "10 km"
    "path": lambda v: v.strip().replace(" ", "/"),  # /Varanus/komodoensis
    **DATE_FORMS, **SPAN_FORMS, **TIME_FORMS, **NUMBER_FORMS, **PART_FORMS,
}


def _days(text: Any) -> tuple:
    """The day that ``text`` means, or the first and the last of a stay."""
    return (day,) if (day := when(str(text))) else span(str(text)) or ()


def part_of(typed: str, params: dict[str, str]) -> str:
    """The gap for something typed that is only a part of one value of the task, or "" when that is not beyond doubt."""
    got = []
    for name, value in params.items():
        v = str(value)
        if _low(v) == _low(typed):
            return ""
        if counted(v) == typed:
            got.append("{" + name + ":count}")
        elif len(typed) < 2:
            continue
        elif AMOUNT.fullmatch(typed) and _low(_PARTS["joined"](v)) == _low(typed):
            got.append("{" + name + ":joined}")
        elif _PARTS["bare"](v) == typed:
            got.append("{" + name + ":bare}")
        elif _PARTS["plain"](v) and _low(_PARTS["plain"](v)) == _low(typed):
            got.append("{" + name + ":plain}")
        elif typed.isdigit() and _PARTS["digits"](v) == typed:
            got.append("{" + name + ":digits}")
        elif _PARTS["end"](v) and _low(_PARTS["end"](v)) == _low(typed):
            got.append("{" + name + ":end}")
        elif len(v.split()) > 1 and len(typed) > 2:
            got += ["{" + name + ":" + k + "}" for k in ("last", "first") if _low(_PARTS[k](v)) == _low(typed)]
    return got[0] if len(got) == 1 else ""


def _filled(m: re.Match, values: dict[str, str]) -> str:
    if m.group(1) not in values:
        return m.group(0)
    v = str(values[m.group(1)])
    if m.group(2) == ":plain" and v.strip()[:1].isalnum():
        return _PARTS["plain"](v) or v.strip()  # it came without the sign
    return _PARTS[m.group(2)[1:]](v) if m.group(2) else v


def _outside_gaps(text: str, fn: Callable[[str], str]) -> str:
    """Apply ``fn`` to the text between ``{gaps}`` only, so a value never lands inside a gap made a moment ago (a
    password "user" inside ``{username}``)."""
    parts = re.split(r"(\{[^{}]*\})", text)
    return "".join(x if i % 2 else fn(x) for i, x in enumerate(parts))


def _bounded(v: str) -> str:
    """``v`` as a whole piece: "user" in "?username=user" is only the second one."""
    return (r"(?<![A-Za-z0-9])" if v[:1].isalnum() else "") + re.escape(v) + (r"(?![A-Za-z0-9])" if v[-1:].isalnum() else "")


_CALENDAR = ("january february march april may june july august september october november december "
             "monday tuesday wednesday thursday friday saturday sunday").split()


def also_called(value: str) -> list[str]:
    """A month or a day of the week as a table may write it: "Jan" for January, "Tuesday" for Tue."""
    it = next((x for x in _CALENDAR if _low(value) in (x, x[:3], "sept" if x == "september" else x)), "")
    return [value, it, it[:3], *(["sept"] if it == "september" else [])] if it else [value]


def _written(v: str) -> list[str]:
    """How an address writes a value: as Python would, as a form sends it, and as a page's own script does ("Lentils,%20raw")."""
    return list(dict.fromkeys([v, quote(v), quote_plus(v), quote_plus(v, safe="*"), quote(v, safe="!*'()~"), quote(v, safe="!*'()~;,/?:@&=+$"),
                               quote_plus(v, safe="!*'()~;,/?:@$")]))


def value_in(text: str, params: dict[str, str]) -> bool:
    """Does a parameter's value occur in ``text`` as a whole piece (not inside a longer word: "user" in "#username")?"""
    for v in (str(x) for x in params.values()):
        if len(v) < 2:
            continue
        for f in {*_written(v), _slug(v), v.replace(" ", "_")}:
            if re.search(_bounded(f), text, flags=re.I):
                return True
    return False


def fill_in(template: Any, values: dict[str, str]) -> Any:
    """Replace ``{name}`` with this run's values; lists and dicts are filled in recursively."""
    if isinstance(template, str):
        return _PLACE.sub(lambda m: _filled(m, values), template)
    if isinstance(template, list):
        return [fill_in(x, values) for x in template]
    if isinstance(template, dict):
        return {k: fill_in(v, values) for k, v in template.items()}
    return template


_URL_IN_TEXT = re.compile(r"https?://[^\s\"'<>`]+")
_ORIGIN = re.compile(r"^(https?://[^/?#]+)")


def templatize(text: str, params: dict[str, str], *, url: bool = False) -> str:
    """Put ``{name}`` where a parameter's value occurs (longest values first).

    Addresses inside text are left alone, and in an address the host never becomes a gap: a user name that happens
    to be part of the site's name ("practice" in practice.example.com) is not a parameter of the site. Values shorter
    than 3 characters only become gaps when they are a whole field or a whole piece of an address (``?page=3``).
    """
    out = str(text or "")
    if not url:
        if period := period_gap(out, params):
            return period
        pieces = re.split(f"({_URL_IN_TEXT.pattern})", out)
        return "".join(p if _URL_IN_TEXT.fullmatch(p) else date_gaps(_templatize_plain(p, params), params) for p in pieces)
    out = _once(out)
    origin = _ORIGIN.match(out)
    head, rest = (origin.group(1), out[origin.end():]) if origin else ("", out)
    for name, value in sorted(params.items(), key=lambda kv: -len(str(kv[1]))):
        v = str(value)
        if not v:
            continue
        if len(v) < 3:
            rest = _outside_gaps(rest, lambda x: re.sub(r"(?<=[=/])" + re.escape(quote_plus(v)) + r"(?=$|[&/#?])",
                                                        "{" + name + "}", x))
            continue
        forms = [(f, "{" + name + "}") for f in (*_written(v), *_written(v.lower()), *_written(v.upper()))]  # /file-extension/EPUB for "epub"
        bare = _PARTS["bare"](v)
        alone = not bare or [_PARTS["bare"](str(x)) for x in params.values()].count(bare) == 1  # not of item 1200 for $1,200
        if alone and bare != v:  # ?amount=1200 for "$1,200"
            forms.append((bare, "{" + name + ":bare}"))
        if alone and (plain := _PARTS["plain"](v)):  # /2a9d8f for "#2a9d8f"
            forms += [(f, "{" + name + ":plain}") for f in (*_written(plain), *_written(plain.lower()), *_written(plain.upper()))]
        if (digits := _PARTS["digits"](v)) and digits != v and len(digits) >= 2:  # /416.html for "CWE-416"
            forms.append((digits, "{" + name + ":digits}"))
        if " " in v:
            forms.append((_slug(v), "{" + name + ":slug}"))  # /htc-touch-hd for "HTC Touch HD"
            forms.append((_clean(v), "{" + name + ":clean}"))
            forms += [(x, "{" + name + ":joined}") for x in _written(_PARTS["joined"](v)) if x]
            forms.append((v.replace(" ", "-"), "{" + name + ":dashed}"))
            forms.append((v.lower().replace(" ", "_"), "{" + name + ":under}"))
            forms.append((v.replace(" ", "_"), "{" + name + "}"))  # /wiki/Mount_Kenya; spaces, _ and - compare as equal
            forms += [(x.replace(" ", "/"), "{" + name + ":path}") for x in (v, v.lower())]
        before_rest = rest
        for f, gap in forms:
            if f and f in rest:  # also right after a sign that is written as a code (%27Varanus)
                rx = _bounded(f).replace("(?<![A-Za-z0-9])", "(?:(?<![A-Za-z0-9])|(?<=%[0-9A-Fa-f]{2}))", 1)
                rest = _outside_gaps(rest, lambda x, rx=rx, gap=gap: re.sub(rx, lambda _m: gap, x))
        if rest == before_rest and v.isdigit() and len(v) >= 3:
            # /info/rfc2616 when param is {"rfc": "2616"}
            pref = re.sub(r"[^a-z]", "", name.lower())
            if len(pref) >= 2:
                rx = rf"(?<=[/_-]{re.escape(pref)}){re.escape(v)}(?=$|[/&?#._-])"
                rest = _outside_gaps(rest, lambda x, rx=rx, gap="{" + name + "}": re.sub(rx, lambda _m: gap, x, flags=re.I))
    return head + date_gaps(rest, params, url=True)


def _templatize_plain(out: str, params: dict[str, str]) -> str:
    for name, value in sorted(params.items(), key=lambda kv: -len(str(kv[1]))):
        v = str(value)
        if not v or (len(v) < 3 and _low(out) != _low(v)):
            continue
        out = _outside_gaps(out, lambda x, v=v, name=name: re.sub(_bounded(v), "{" + name + "}", x, flags=re.I))
    return out


def short_in_name(name: str, params: dict[str, str], task: str) -> str:
    """A value of one or two signs in a longer name ("M Index" for "open the M index"): only when the task says the whole
    name, since a lone letter or digit may stand anywhere."""
    if "{" in name or not re.search(_bounded(name), task, re.I):
        return name
    for n, v in params.items():
        v = str(v)
        if 0 < len(v) < 3 and v.isalnum() and _low(name) != _low(v) and len(re.findall(_bounded(v), name)) == 1:
            return re.sub(_bounded(v), "{" + n + "}", name)
    return name


def lone_letter(name: str, task: str) -> str:
    """The letter in a two-word link the task names whole ("M Index" for "open the M index"), if it stands there once: the
    model often names only what comes after it, and the next task has another letter."""
    if "{" in name or len(name.split()) != 2 or not re.search(_bounded(name), task, re.I):
        return ""
    got = [w for w in name.split() if re.fullmatch(r"[A-Z]", w)]
    return got[0] if len(got) == 1 and len(re.findall(_bounded(got[0]), task, re.I)) == 1 else ""


def _once(address: str) -> str:
    """An address that the site encoded twice ("?q=nessun%2Bdorma%2B", "%2520"), encoded once."""
    x = re.sub(r"%25(?=[0-9a-f]{2})", "%", address, flags=re.I)
    return re.sub(r"(?<!%2B)(?<=[a-z0-9]{2})%2B(?=$|[&#])", "", re.sub(r"(?<!%2B)(?<=\w)%2B(?=[a-z0-9])", "%20", x, flags=re.I), flags=re.I) if "%2B" in x.upper() else x


def _decoded(part: str) -> str:
    part = _once(part)
    path, _, query = part.partition("?")
    return _low(unquote(re.sub(r"(?<=\w)\+(?=\w)", " ", path))) + ("?" + "&".join(_low(unquote_plus(kv)) for kv in query.split("&") if kv) if query else "")


# a query value that is a session id or a cache buster (``_sid=a6bae056f``): it is new on every visit
_TOKEN = re.compile(r"[0-9a-f]{8,}|(?=[a-z0-9_-]*\d)(?=[a-z0-9_-]*[a-z])[a-z0-9_-]{16,}", re.I)


def _ids(s: str) -> str:
    """Numbers and opaque ids (``/product/01ma376dd82h7rjxe9``) masked: what a link chosen by a task value may change."""
    return re.sub(r"[a-z0-9]*\d[a-z0-9]*", "#", s)


def _names_same(recorded: str, want: str, have: str) -> bool:
    """/item/O73113/the-{object}-salt-cellar-unknown and /item/O33883/the-heneage-jewel-locket-hilliard: the same kind of
    address, whose last part starts with the name asked for and then describes that one thing."""
    r, w, h = (x.partition("?")[0].strip("/").split("/") for x in (recorded, want, have))
    if len(r) < 2 or not len(r) == len(w) == len(h) or [_ids(x) for x in w[:-1]] != [_ids(x) for x in h[:-1]] or "{" in "".join(r[:-1]):
        return False
    gap = re.match(r"(?:(?:the|an?)-)?\{\w+(?::\w+)?\}(?=-)", r[-1])
    rest = re.sub(r"[\s_-]+", "-", r[-1][gap.end():]) if gap else ""
    name = _low(w[-1])[:-len(rest)] if rest and _low(w[-1]).endswith(_low(rest)) else ""
    return len(name) > 5 and _low(h[-1]).startswith(name + "-")


_DAY_GAP = re.compile(r"\{\w+:(?:date|time|from|to)\d+\}")


def _path_matches(recorded: str, current_url: str, values: dict[str, str], *, ids_follow: bool = False) -> bool:
    """``ids_follow``: the step's target was chosen by a task value (a product link), so numbers in the address it
    opens (``prod.html?id=2``) belong to that value and may differ; everything else must still agree."""
    want = _decoded(untracked(fill_in(recorded, values)))
    have = _decoded(_path_key(current_url))
    dashed = lambda x: re.sub(r"[\s_-]+", "-", x)  # noqa: E731 - /ipod-nano is "iPod Nano"
    if any(dashed(_low(fill_in(gap, values))) not in dashed(have) for gap in _DAY_GAP.findall(recorded) if ids_follow or ":time" not in gap):
        return False  # a day is no number that comes with the thing
    if "{*}" in want:
        want = _taken(want, have)
    if want == have:
        return True
    want, have = dashed(want), dashed(have)
    if ids_follow and "{" in recorded and all(str(v).isascii() for v in values.values()):
        native = lambda x: re.sub(r"[^\x00-\x7f]+", "~", _ids(x))  # noqa: E731 - /kanji/321-bamboo-\u7af9: its number and its own sign
        if native(want) == native(have):
            return True
    if want == have or (ids_follow and (_ids(want) == _ids(have) or _names_same(recorded, want, have))):
        return True
    # the query may carry a session token or a cache buster: the path must agree, and every recorded key=value
    wp, _, wq = want.partition("?")
    hp, _, hq = have.partition("?")
    if _low(wp) != _low(hp) and _mask(wp) != _mask(hp):
        return False
    if _low(wp) != _low(hp) and not ids_follow and not _holds_values(recorded, hp, values):
        return False  # /item/4 vs /item/5 is a different page, unless the task's own number stands there and another one varies
    want_q = {_low(kv) for kv in wq.split("&") if kv and not _TOKEN.fullmatch(kv.partition("=")[2])}
    have_q = {_low(kv) for kv in hq.split("&") if kv}
    keys = {x.partition("=")[0] for x in have_q}
    want_q = {x for x in want_q if not (x.endswith("={*}") and x[:-4] in keys)}  # a field the task fills in: any value
    if ids_follow:
        # one product has a variant id in its address, another has none
        want_q = {x for x in want_q if x.partition("=")[0] in keys or _ids(x.partition("=")[2]) != "#"}
        want_q, have_q = {_ids(x) for x in want_q}, {_ids(x) for x in have_q}
    return want_q <= have_q


def _holds_values(recorded: str, path: str, values: dict[str, str]) -> bool:
    """Does ``path`` say the task's values where ``recorded`` does? Only the other numbers in it may differ."""
    if not _PLACE.search(recorded.partition("?")[0]):
        return False
    held = {ord(d): chr(0xE000 + i) for i, d in enumerate("0123456789")}  # the digits of a value, told from those around it
    want = _decoded(_PLACE.sub(lambda m: _once(unquote(_filled(m, values))).translate(held), recorded.partition("?")[0]))
    rx = "".join(r"\d+(?:,\d{3})*" if x.isdigit() else ".+" if x == "{*}" else re.escape(x)
                 for x in re.split(r"([0-9]+|\{\*\})", re.sub(r"[\s_-]+", "-", want)) if x)
    return bool(re.fullmatch(rx.translate({v: chr(k) for k, v in ((k, ord(c)) for k, c in held.items())}), path, re.I))


def _says_numbers(recorded: str, before: str, url: str, values: dict[str, str]) -> bool:
    """Does ``url`` say each value with a number in it that ``recorded`` has and ``before``, the page it came from, has not?"""
    even = lambda x: re.sub(r"[\s_-]+", "-", _decoded(x))  # noqa: E731
    new = [_filled(m, values) for m in _PLACE.finditer(recorded) if m[0] not in before]
    return all(re.search(_bounded(even(v)), even(_path_key(url))) for v in new if re.search(r"\d", v))


def _taken(want: str, have: str) -> str:
    """``want`` with what stands in ``have`` where it takes anything (``{*}``), if the rest of that part agrees."""
    even = lambda x: re.sub(r"[\s_-]+", "-", x)  # noqa: E731
    fits = lambda w, h: re.fullmatch(".+".join(re.escape(even(x)) for x in w.split("{*}")), even(h), re.I)  # noqa: E731
    (wp, sep, wq), (hp, _, hq) = want.partition("?"), have.partition("?")
    ws, hs, theirs = wp.split("/"), hp.split("/"), hq.split("&")
    if len(ws) == len(hs):
        ws = [h if "{*}" in w and fits(w, h) else w for w, h in zip(ws, hs)]
    return "/".join(ws) + sep + "&".join(next((h for h in theirs if "{*}" in w and fits(w, h)), w) for w in wq.split("&"))


def open_words(url: str, words: set[str]) -> str:
    """Let what a suggestion said of the thing it names ("Czech Republic" beside "Prague") be another thing's, in an address
    or in the line of the answer."""
    forms = sorted({f for w in words for f in (*_written(w), _slug(w), w.replace(" ", "_"))}, key=len, reverse=True)
    if not forms:
        return url
    rx = re.compile(r"(\{[^{}]*\})|(?:(?<![A-Za-z0-9])|(?<=%[0-9A-Fa-f]{2}))(?:" + "|".join(map(re.escape, forms)) + r")(?![A-Za-z0-9=])", re.I)
    out = rx.sub(lambda m: m[1] or "{*}", url)
    return out if re.search(r"\{\w|[^\W\d_]{3}", out.replace("{*}", "")) else url  # something has to hold it


def open_fields(url: str, fields: set[str]) -> str:
    """Let the query keys in ``fields`` hold any value: a form sends its own code for a choice (``size=2`` for "Two")."""
    head, sep, query = url.partition("?")
    if not (sep and fields):
        return url
    return head + "?" + "&".join(k + "={*}" if eq and "{" not in v and unquote_plus(k) in fields else k + eq + v
                                 for k, eq, v in (kv.partition("=") for kv in query.split("&")))


def mirrored(before: str, after: str) -> set[str]:
    """The parts of a page's address that changed while it stayed the same page: where it notes what is in its boxes."""
    a, b = urlsplit(before), urlsplit(after)
    old = parse_qsl(a.query, keep_blank_values=True)
    return {k for k, v in parse_qsl(b.query, keep_blank_values=True) if (k, v) not in old} if a.path == b.path else set()


def _shown(needle: str, text: str, *, loose: bool = True) -> bool:
    n = _low(needle)
    if not n:
        return False
    t = _low(text)
    return n in t or (loose and _mask(needle) in _mask(text))


def _blank_secret(step: dict) -> dict:
    out = dict(step)
    if (out.get("target") or {}).get("type") == "password" and out.get("value") and not str(out["value"]).startswith("{"):
        out["value"] = "(secret)"
    return out


# ---- traces --------------------------------------------------------------------------------------------------------

@dataclass
class Trace:
    """What happened, step by step, so a failure can be placed: first step, middle, the very end, or a misreading."""

    run_id: str = field(default_factory=lambda: secrets.token_hex(6))
    mode: str = ""  # cold | replay | repair | like | pieces | fallback
    task_hash: str = ""
    site: str = ""
    start_url: str = ""
    steps: list[dict] = field(default_factory=list)
    turns: list[dict] = field(default_factory=list)
    planned_steps: int = 0  # how many steps the saved route has (replay), for "how far did it get"
    failed_at: int | None = None
    failure: str = ""  # target_missing | target_ambiguous | off_route | no_change | value_mismatch | approval | external | frozen | timeout | gave_up | model_error | answer_missing
    sent: list[str] = field(default_factory=list)
    outcome: str = ""
    hide: list[str] = field(default_factory=list)  # passwords typed in this run: scrubbed from everything saved
    confirm: dict | None = None  # what the run stopped at because nobody had said yes to it
    began: float = field(default_factory=time.monotonic)
    open_s: float | None = None  # how long the start page took
    phases: dict[str, float] = field(default_factory=dict)  # phase -> cumulative seconds (open, route, replay, observe, model, act, fallback)
    downloads: list[dict[str, Any]] = field(default_factory=list)
    private: bool = False  # signed-in/private session trace: always redacted and marked isolated

    def at(self) -> float:
        """Seconds into the run. Every step and turn has the moment it ended, so time spent between them shows."""
        return round(time.monotonic() - self.began, 2)

    def record_phase(self, name: str, seconds: float) -> None:
        if seconds > 0:
            self.phases[name] = round(self.phases.get(name, 0.0) + float(seconds), 4)

    def turn(self, **row: Any) -> None:
        self.turns.append({**row, "at": self.at()})

    def add(self, **row: Any) -> dict:
        row = _blank_secret(row)
        row.setdefault("i", len(self.steps))
        row.setdefault("at", self.at())
        self.steps.append(row)
        return row

    def to_dict(self) -> dict[str, Any]:
        done = sum(1 for s in self.steps if s.get("ok"))
        elapsed = self.at()
        phases_out = {k: round(v, 3) for k, v in self.phases.items()}
        accounted = sum(phases_out.values())
        out = {
            "run_id": self.run_id, "mode": self.mode, "task_hash": self.task_hash, "site": self.site,
            "start_url": self.start_url, "steps": self.steps, "turns": self.turns, "planned_steps": self.planned_steps,
            "steps_ok": done, "failed_at": self.failed_at, "failure": self.failure, "sent": self.sent[:20],
            "outcome": self.outcome, "open_s": self.open_s, "elapsed_s": elapsed,
            "phases": phases_out, "unaccounted_s": round(max(0.0, elapsed - accounted), 3),
        }
        if self.private:
            out["private"] = True
            out["redacted"] = True
        if self.downloads:
            out["downloads"] = [
                {k: d.get(k) for k in ("filename", "size_bytes", "sha256", "lines", "url", "preview")}
                for d in self.downloads[:10]
            ]
        return _scrub(out, self.hide, redact_tokens=self.private) if (self.hide or self.private) else out


_SECRET_TOKEN_RE = re.compile(
    r"(?:Bearer\s+[A-Za-z0-9._~+/=-]{8,}|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}|"
    r"(?i:token|session|auth|api[_-]?key|secret)=[^&\s\"']{4,})"
)


_SECRET_PARAM = re.compile(r"([?&](?:[\w-]*token|session\w*|sid|auth\w*|api[_-]?key|access[_-]?key|secret|sig(?:nature)?)=)([^&#{}\s\"']+)", re.I)


def without_tokens(url: str) -> str:
    """An address as it may be kept: the code of a sign-in in it is not, and is not looked at when it is compared either (see _path_matches)."""
    code = lambda m: _TOKEN.fullmatch(m[2]) or re.fullmatch(r"[\w-]{8,}\.[\w.-]{8,}", m[2]) or not re.match(r"[?&](?:session|sid|auth)", m[1], re.I) and re.fullmatch(  # noqa: E731 - "session=2024-25-winter"
        r"(?=.*\d)(?=.*[a-z]).{12,}", unquote(m[2]), re.I)
    return _SECRET_PARAM.sub(lambda m: m[1] + "{*}" if code(m) else m[0], url)


def hide_in_addresses(text: str, hide: list[str]) -> str:
    """A form sent by GET puts the password in the address the page then has."""
    return _URL_IN_TEXT.sub(lambda m: _scrub(m[0], hide), text) if hide else text


def _scrub(obj: Any, hide: list[str], *, redact_tokens: bool = False) -> Any:
    """A form sent by GET puts the password in the address (``?password=...``): no copy of it may reach a trace."""
    if isinstance(obj, str):
        for v in sorted({str(h) for h in hide if h}, key=len, reverse=True):
            for f in _written(v):
                obj = re.sub(r"(?<![A-Za-z0-9])" + re.escape(f) + r"(?![A-Za-z0-9])", "(secret)", obj)
        if redact_tokens:
            obj = _SECRET_TOKEN_RE.sub("(redacted)", obj)
        return obj
    if isinstance(obj, list):
        return [_scrub(x, hide, redact_tokens=redact_tokens) for x in obj]
    if isinstance(obj, dict):
        return {k: _scrub(v, hide, redact_tokens=redact_tokens) for k, v in obj.items()}
    return obj


def classify_failure(trace: dict[str, Any], *, graded: str = "") -> str:
    """Where a failed run went wrong.

    ``external``: the site was down, blocked us, or showed a human check. ``safety_stop``: it needed approval.
    ``misunderstanding``: every step passed its check and the run claimed success, but the result is wrong.
    ``first_step`` / ``late`` / ``mid``: a step failed; late means at least 70% of the route was done.
    """
    failure = trace.get("failure") or ""
    if failure == "external":
        return "external"
    if failure == "approval":
        return "safety_stop"
    if trace.get("outcome") == "done" and graded == "wrong":
        return "misunderstanding"
    steps = trace.get("steps") or []
    at = trace.get("failed_at")
    if at is None:
        at = sum(1 for s in steps if s.get("ok"))
    total = max(trace.get("planned_steps") or 0, len(steps), 1)
    if at <= 0:
        return "first_step"
    if at / total >= 0.7:
        return "late"
    return "mid"


# ---- the browser side ------------------------------------------------------------------------------------------------

FRAME_ELEMENTS = 80  # listed from all child frames together: a page with adverts has hundreds that nobody needs
MAX_FRAMES = 4  # child frames looked into (visible ones, at least 60x40)
PICTURE_PX = 12_000  # of a page's height
SEE_PX, SEE_LONG = 1_150_000, 1568  # a larger picture is shrunk before a model sees it, and a place in it is then another place on the page
NO_TARGET = ("keep", "peek", "goto", "press", "scroll", "back", "switch_tab", "close_tab", "wait", "click_at")  # verbs that may have no element


def drop_text(text: str) -> str:
    """A Playwright selector for the element whose whole visible text is ``text``."""
    return "text=" + json.dumps(squash(text))


def _frame_key(frame: Any) -> str:
    """What a frame is called. The frames of adverts have the whole advert as their name: it goes beside every element
    of the frame, so a long one is cut."""
    key = frame.name or _path_key(frame.url)
    return key if len(key) <= 100 else f"{key[:40]}~{hashlib.sha1(key.encode('utf-8', 'replace')).hexdigest()[:8]}"


_KEYS = {"down": "ArrowDown", "up": "ArrowUp", "left": "ArrowLeft", "right": "ArrowRight", "esc": "Escape", "return": "Enter", "del": "Delete", "space": " "}


def _key(value: Any) -> str:
    """The browser's name of a key: "Down" is ArrowDown."""
    return _KEYS.get(str(value or "Enter").strip().lower(), str(value or "Enter"))


class Gone(PageError):
    """The control was taken off the page (drawn again) before the step touched it: nothing has happened yet."""


class NeedsConfirm(NeedsApproval):
    """The step would commit to something, and nobody has said yes to that. ``about`` says what it is."""

    def __init__(self, about: dict[str, Any]):
        self.about = about
        what = f"{about['action']} {about['control']!r}" if about.get("control") else about["action"]
        super().__init__(f"this step commits to something ({about['why']}) and needs its own yes: {what} on {about['page']}")


def _sign_lines(signs: list) -> list[str]:
    """What pictures and symbols say, as lines of the page: ``Picture "Blue Kettle": Sold out``."""
    return [f"Picture {json.dumps(squash(at), ensure_ascii=False)}: {squash(says)}" for at, says in signs]


_FRAME_ANCHOR_JS = r"""fe => {
  if (!document.body || !document.body.contains(fe)) return null;
  const seen = n => { const p = n.parentElement; return /\S/.test(n.data) && p && !['SCRIPT', 'STYLE', 'NOSCRIPT'].includes(p.tagName) && p.getClientRects().length > 0; };
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, n => seen(n) ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_SKIP);
  w.currentNode = fe; const p1 = w.previousNode(), p2 = p1 ? w.previousNode() : null;
  w.currentNode = fe; const n1 = w.nextNode();
  const r = fe.getBoundingClientRect();
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  return {
    p2: p2 ? norm(p2.data).slice(-40) : '',
    p1: p1 ? norm(p1.data).slice(-40) : '',
    n1: n1 ? norm(n1.data).slice(0, 40) : '',
    onScreen: r.height > 0 && r.bottom > 0 && r.top < innerHeight,
  };
}"""


def _anchor_rx(s: str) -> str:
    return r"\s+".join(re.escape(w) for w in squash(s).split())


def _place_frame_texts(main_text: str, framed: list[tuple[dict[str, Any] | None, str]]) -> str:
    """Insert each child iframe's text where the iframe stands in ``main_text``; unmatched frames go at the end."""
    if not framed:
        return main_text
    if not main_text.strip():
        return "\n".join(t for t in (main_text, *(x for _, x in framed)) if t.strip())
    placed: list[tuple[int, int, str]] = []
    tail: list[str] = []
    search_from = 0
    for idx, (anchor, ftext) in enumerate(framed):
        pos = -1
        if anchor:
            p2, p1, n1 = anchor.get("p2") or "", anchor.get("p1") or "", anchor.get("n1") or ""
            patterns: list[tuple[str, bool]] = []
            if p1 and n1:
                if p2:
                    patterns.append((_anchor_rx(p2) + r"\s*" + _anchor_rx(p1) + r"(?=\s*" + _anchor_rx(n1) + ")", False))
                patterns.append((_anchor_rx(p1) + r"(?=\s*" + _anchor_rx(n1) + ")", False))
            elif p1:
                if p2:
                    patterns.append((_anchor_rx(p2) + r"\s*" + _anchor_rx(p1), False))
                patterns.append((_anchor_rx(p1), False))
            elif n1:
                patterns.append((_anchor_rx(n1), True))
            for pat, before in patterns:
                m = re.search(pat, main_text[search_from:], re.I)
                if m:
                    pos = search_from + (m.start() if before else m.end())
                    search_from = pos
                    break
        if pos >= 0:
            placed.append((pos, idx, ftext))
        else:
            tail.append(ftext)
    out = main_text
    for pos, _idx, ftext in sorted(placed, key=lambda x: (x[0], x[1]), reverse=True):
        out = out[:pos] + "\n" + ftext + "\n" + out[pos:]
    if tail:
        out = out + "\n" + "\n".join(tail)
    return out


def _with_frames(main_text: str, framed: list[tuple[Any, str]]) -> tuple[str, list[str]]:
    """The page's text with that of its frames, and the texts of the frames on the screen. Only a page long enough to be cut for the
    model needs each frame in its place: finding that takes a question to every frame, and a page is looked at many times."""
    if len(main_text) + sum(len(t) for _, t in framed) <= TEXT_CHARS:
        return "\n".join(x for x in (main_text, *(t for _, t in framed)) if x), []
    at: list[tuple[dict[str, Any] | None, str]] = []
    for f, t in framed:
        anchor = None
        with contextlib.suppress(Exception):
            anchor = f.frame_element().evaluate(_FRAME_ANCHOR_JS)
        at.append((anchor, t))
    return _place_frame_texts(main_text, at), [t for a, t in at if a and a.get("onScreen")]


# A script can remove itself long before the first look at the DOM. Remember
# active content from document creation; never requalify the same document.
_PLAIN_PAGE_JS = r"""(() => {
  if (window !== top) return;
  let plain = true;
  const observer = new MutationObserver(records => {
    for (const record of records) for (const node of record.addedNodes) {
      if (node.nodeType !== 1) continue;
      if (node.matches('script,iframe,frame,object,embed,svg,template,meta[http-equiv="refresh" i]') ||
          [...node.attributes].some(a => /^on/i.test(a.name) || /^\s*javascript:/i.test(a.value.replace(/[\n\r\t]/g,'')))) {
        plain = false;
        observer.disconnect();
        return;
      }
    }
  });
  observer.observe(document, {subtree: true, childList: true});
  document.addEventListener('DOMContentLoaded', () => observer.disconnect(), {once: true});
  Object.defineProperty(window, '__compassPlain', {
    get: () => plain && document.readyState === 'complete' && !window.opener &&
               !document.scripts.length && !document.getAnimations().length
  });
})();"""


# For "may another tool start the task again?" once a step was done: only these are certainly no deed. Two kinds of host that only count or advertise,
# Cloudflare's own address, and addresses that do nothing but look up. Not "/search", "/track", "/events" or "/graphql": other things are sent there
# too. Names of buttons are no help either: "Get tickets", "In den Warenkorb".
_COUNTS_FOR_OTHERS = re.compile(r"(?:^|\.)(?:nr-data\.net|google-analytics\.com|analytics\.google\.com|googletagmanager\.com|fundingchoicesmessages\.google\.com|clarity\.ms|hotjar\.io"
                                r"|cookielaw\.org|cloudflareinsights\.com|monorail-edge\.shopifysvc\.com|ezoic\.net|browser-intake-[\w-]+\.com)$", re.I)
_COUNTS_HERE = re.compile(r"/(?:wp-json/(?:complianz/v1/track|wp-statistics/v2/hit)|(?:matomo|piwik)\.php)$")  # counters that a site runs itself, by the addresses they always have
_LOOKS_UP = re.compile(r"/(?:_?msearch|search-?(?:results?|refiners?|facets?|hits)|autocomplete|typeahead)/?$", re.I)


def _without_section(url: str) -> str:
    """An address without the place on its page; "#/reports" is a page of its own."""
    return re.sub(r"#(?![!/]).*", "", url)


def no_deed(request: Any) -> bool:
    """Is what a page sends here certainly only a question or a count, so that the same may be sent again? In doubt it is not."""
    if request.method.upper() != "POST" or request.resource_type == "document":
        return False
    parts = urlsplit(request.url)
    if parts.path.startswith("/cdn-cgi/") or parts.path.endswith("/~partytown/proxytown") or _COUNTS_HERE.search(parts.path) or _other_site(request) and (_COUNTS_FOR_OTHERS.search(parts.hostname or "") or _ADVERTS.search(parts.hostname or "")):
        return True
    if urlsplit(request.frame.url).path == parts.path:  # a page that posts to itself: what its own buttons do comes there too
        return False
    return bool(_LOOKS_UP.search(parts.path)) and not _ACTS.search(parts.path) and not _also_acts(request)


class Tab:
    """One action tab (and the tabs it opens). Every call runs on the browser's own thread.

    A click that opens a new tab or popup moves to it, as a person would; ``switch_tab`` and ``close_tab`` move back.
    Alerts, confirms and prompts are accepted and what they said is added to the page text (``Dialog: ...``).
    Elements inside visible child frames are listed and acted on like the rest, each spec naming its frame.
    """

    def __init__(self, web: Web, url: str, *, download_dir: str | Path | None = None, brisk: bool = False):
        self.web = web
        self.start_url = self.began = url
        self._ready_at: str | None = None
        self._was: list | None = None  # address, length of the text, elements and document when the page last came to rest
        self.brisk = brisk  # following a saved route: do not wait for what other sites send (adverts, statistics)
        self.confirm: Callable[[dict], bool] | None = web.confirm if hasattr(web, "confirm") else None
        self.cleared = False  # the step being done may commit: someone said yes to it
        self._waits, self._since = False, 0.0  # does the step only wait, and when was the last one that did more
        self._link, self._control = False, ""  # is what is clicked a link with the name of a commit ("Delete"), and its name
        if self.confirm is not None:
            web._stops = self.stops  # before the page opens: it may send something by itself
        self.session = BrowserSession(web, url, settle=False, snapshot=False, init_script=_PLAIN_PAGE_JS)
        self.sent: list[str] = []
        self._asked: dict[Any, str] = {}
        self.did: list[str] = []  # what may have done something: no other tool starts the task again after that
        self._stepped = False  # a step was done: what pages send before that they send whoever opens them
        self.said_numbers: list[str] = []  # those of the saved task that are no value of it
        self.only_asks = False
        self.committed = ""  # what the last step committed to, as its control says
        self._unasked: list[str] = []  # browser dialogs refused because nobody had said yes
        self.dialogs: list[str] = []
        self.table: Any = None  # the last answer when it was more than one value: a dict, or one for each thing of a list
        self.told_more = False  # whether the model was asked if the list goes on
        self.strayed = False  # a list was read on: the page is no longer where the steps led
        self.other_row = False  # the row that the answer stood in was read, and it is about something else here
        self.noted: list[dict[str, str]] = []  # what an open model noted beside its steps, in this run
        self.aside: list[dict[str, str]] = []  # of these, what typing on their page put in doubt: it holds if the next step leaves that page
        self.looks: list[tuple[int, str, str]] = []  # how many steps were done before each look of the model, what the page said, and its again.face
        self.kept: list[dict[str, str]] = []  # values noted on earlier pages, in the order of the route's ``keep`` steps
        self.peeked: list[dict[str, str]] = []  # read-only pages fetched in parallel via ``peek``
        self._say = ""  # what the step being done answers a prompt() with
        self.downloads: list[dict[str, Any]] = []
        self.picked: dict[int, tuple[str, dict]] = {}  # step -> the value that names it, and the step on what the model said is meant
        self.stood: list[str] = []  # what stood where the answer comes, before the first saved step
        self._had = 0  # how many files had come before this step
        self._coming: list[str] = []  # names of files that are still arriving
        self._lost: list[str] = []  # and of those that never did
        self.attachments: list[dict[str, Any]] = []
        self.account: str = ""
        self._owns_download_dir: bool = download_dir is None
        self._download_dir: Path | None = Path(download_dir) if download_dir is not None else None
        if self._download_dir is not None:
            self._download_dir.mkdir(parents=True, exist_ok=True)
        self.nav_log: list[str] = [url] if url else []
        self._typed = ""  # what was filled in last
        self._at_section = ""  # the address whose section was last gone to
        self._read_to: tuple = ("", 0)  # how far down the text the scrolls of this page went: see ``read_on``
        self._entered: set[str] = set()  # what this run typed: a box that still holds it shows no result
        self.begins: list[str] | None = None  # [] while an agent drives: an option that only begins with the words will do
        self.codes: dict[str, str] = {}  # field of an address -> what the list calls the option chosen for it: "VA" for "Virginia"
        self.chose_in = ""  # the control whose own list an option was last picked from
        self.day_in = ""  # the control whose calendar a day was last picked in
        self._pending: list[Any] = []  # tabs opened by the page, not yet moved to
        self.words: list[str] = []  # what the task is about: on a crowded page the controls it names are listed
        self._idx_frame: dict[int, Any] = {}  # element number -> its frame, from the last look
        self._marks: dict[str, Any] = {}  # mark -> the frame of the element resolve marked with it
        self._visual_leases: list[VisualLease] = []  # live leases for canvas/svg regions from last observe()

        def listen(_b):
            self._watch(self.session._tab)
            for dl in self.session._files:  # the start address is itself a file
                self._capture_download(dl)
            ctx = self.session._own_context or self.session._tab.context

            def on_page(page):
                self.session._watch_tab(page)
                self._pending.append(page)
            ctx.on("page", on_page)
            if self.session._own_context is not None:  # a new tab too, from its first request on
                self._listen(ctx)
        self.session._run(listen)
        self.settle(most_s=6.0, quiet_ms=300)
        if self.status() in (500, 502, 503, 504) and "out of order" in self.refused():  # often gone a moment later: load it once more
            with contextlib.suppress(Exception):
                self.on(lambda t: (t.wait_for_timeout(1500), t.goto(url, wait_until="domcontentloaded", timeout=15000)))
                self.settle(most_s=6.0, quiet_ms=300)
        try:
            self.began, self.start_text = self.state()  # what the page said before any step: it proves nothing about them
        except Exception:  # noqa: BLE001
            self.start_text = ""

    def on(self, fn: Callable[[Any], Any], limit: float | None = None) -> Any:
        s = self.session
        thread = s._thread

        def work(_b):
            prev = thread._current_tab
            thread._current_tab = s._tab
            try:
                return fn(s._tab)
            finally:
                thread._current_tab = prev
        return s._run(work, limit=limit or CALL_S)

    def _asked_for(self, request: Any) -> None:
        """Note what may be a deed as it is sent: the answer may come late, or never."""
        try:
            if not self._stepped or request.method.upper() in ("GET", "HEAD", "OPTIONS") or request.resource_type not in ("document", "xhr", "fetch") or no_deed(request):
                return
            self._asked[request] = f"{request.method} {request.url[:200]}"
            self.did.append(self._asked[request])
        except Exception:  # noqa: BLE001 - in doubt it did something
            self.did.append("?")

    def _never_left(self, request: Any) -> None:
        """A dead tracker, or the guard let it not."""
        if request in self._asked and (request in self.web.__dict__.get("unsent", ()) or re.search(
                "NAME_NOT_RESOLVED|CONNECTION_REFUSED|ADDRESS_UNREACHABLE|BLOCKED_BY_(?:CLIENT|CSP)", str(request.failure or ""))):
            with contextlib.suppress(ValueError):
                self.did.remove(self._asked.pop(request))

    def _listen(self, where: Any) -> None:
        where.on("request", self._asked_for)
        where.on("requestfailed", self._never_left)

    def _watch(self, page: Any) -> None:
        def answered(response):  # not when the reply is read to its end: some pages never do that
            try:
                request = response.request
                counter = _other_site(request) and _STATISTICS.search(urlsplit(request.url).path)  # visitor statistics
                if (request.method.upper() not in ("GET", "HEAD", "OPTIONS") and request.resource_type in ("document", "xhr", "fetch")
                        and not (counter and request.resource_type != "document")):
                    self.sent.append(f"{request.method} {request.url[:200]}")
            except Exception:  # noqa: BLE001
                pass

        def dialog(d):
            try:
                self.dialogs.append(squash(d.message)[:300])
                if self.confirm is not None and (not self.cleared or self._waits) and d.type == "confirm" and grave_question(d.message):
                    self._unasked.append(squash(d.message)[:200])
                    d.dismiss()
                elif d.type == "prompt" and not self._say:  # an empty answer could rename a thing to nothing
                    self.dialogs[-1] += " (it asks for a text; nothing was given. Do that click again with value = the text)"
                    d.dismiss()
                elif d.type == "prompt":
                    d.accept(self._say)
                else:
                    d.accept()
            except Exception:  # noqa: BLE001
                pass
        def download(dl):
            self._capture_download(dl)

        if self.session._own_context is None:
            self._listen(page)
        page.on("response", answered)
        page.on("dialog", dialog)
        page.on("download", download)

    def _capture_download(self, dl: Any) -> None:
        """Save a browser-triggered download into a private temp folder and record its verified metadata/preview."""
        raw_name = str(getattr(dl, "suggested_filename", "") or "download.bin")
        page = _without_section(str(getattr(getattr(dl, "page", None), "url", "") or ""))
        self._coming.append(raw_name)
        try:
            safe_name = re.sub(r"[^\w. ()+-]+", "_", Path(raw_name).name).strip("._ ")[-120:] or "download.bin"
            if self._download_dir is None:
                self._download_dir = Path(tempfile.mkdtemp(prefix="compass_dl_"))
            dest = free_path(self._download_dir, safe_name)
            dl.save_as(str(dest))
            size = dest.stat().st_size
            with dest.open("rb") as f:
                digest = hashlib.file_digest(f, "sha256").hexdigest()
            text = file_text(dest.read_bytes()) if size <= MOST_BYTES else ""
            self.downloads.append({
                "filename": raw_name[:160],
                "path": str(dest),
                "size_bytes": size,
                "sha256": digest[:16],
                "url": str(getattr(dl, "url", "") or "")[:300],
                "page": page,  # where it was asked for
                "lines": text.count("\n") + 1 if text else 0,
                "truncated": len(text) > MAX_DOWNLOAD_PREVIEW_CHARS,
                "preview": text[:MAX_DOWNLOAD_PREVIEW_CHARS],
                "text": text,
            })
        except Exception:  # noqa: BLE001 - never crash the browser loop on a download hook
            self._lost.append(raw_name)
        finally:
            self._coming.remove(raw_name)

    def arrived(self, most_s: float = DOWNLOAD_S) -> bool:
        """Wait for files that have begun to arrive, within the time the run has left."""
        end = time.monotonic() + most_s
        with contextlib.suppress(TimeoutError, PageError):  # out of time, or a page that no longer answers
            while self._coming and self.session._web._left(end - time.monotonic()) > 0:
                self.on(lambda tab: tab.wait_for_timeout(100))
        return not self._coming

    def files(self) -> list[dict[str, Any]]:
        """The files this run downloaded, for the caller. ``path`` only when they are kept."""
        self.arrived()
        keys = ("filename", "size_bytes", "sha256", "lines", "truncated", "url", "preview", *(() if self._owns_download_dir else ("path",)))
        return [{k: d.get(k) for k in keys} for d in self.downloads]

    def tell_files(self, notes: dict[str, Any], trace: Trace | None = None) -> None:
        """Put this run's files in its result, and the names of those that began to arrive and never got here."""
        if got := self.files():
            notes["downloads"] = got
            if trace is not None:
                trace.downloads = list(self.downloads)
        if missing := [*self._lost, *self._coming]:
            notes["downloads_missing"] = missing

    def picture(self, path: str | Path) -> str:
        """Save the whole page as it is now, as .png, .jpg or .pdf. A file that is there already is not written over."""
        path = Path(path).expanduser().absolute()
        path.parent.mkdir(parents=True, exist_ok=True)
        path = free_path(path.parent, path.name)

        def take(tab) -> None:
            with contextlib.suppress(Exception):  # images still on their way; a page that never stops asking is not waited for
                tab.wait_for_load_state("networkidle", timeout=3000)
            if path.suffix.lower() == ".pdf":
                tab.pdf(path=str(path), print_background=True)
            else:
                tall = min(tab.evaluate("Math.max(document.documentElement.scrollHeight, innerHeight)"), PICTURE_PX)
                tab.screenshot(path=str(path), full_page=True, clip={"x": 0, "y": 0, "width": tab.evaluate("innerWidth"), "height": tall}, timeout=15_000)
        self.on(take)
        return str(path)

    def load_pictures(self) -> None:
        """Images load from now on, and those of this page now. Nothing the page does because of that may send anything."""
        def load(tab) -> None:
            self.web.seen, self.session._web._acted, self.session._web._step = True, True, "looks"
            for f in (tab.main_frame, *self._frames(tab)):
                with contextlib.suppress(Exception):
                    f.evaluate(LOAD_IMAGES_JS)
            with contextlib.suppress(Exception):
                tab.wait_for_load_state("networkidle", timeout=3000)
        if not self.web.seen:
            self.on(load)

    def see(self, sel: str = "", value: str = "") -> tuple[bytes, str]:
        """What a person would see now, as a JPEG, and in words which part of the window it is: all of it, one element, or a part
        given as "x,y,WxH". One pixel of the picture is one of the window, so that a place in it can be clicked."""
        def take(tab) -> tuple[bytes, str]:
            wide, high = tab.evaluate("[innerWidth, innerHeight]")
            box = {"x": 0, "y": 0, "width": wide, "height": high}
            if sel:
                e = self._in(tab, sel).locator(sel).first
                e.scroll_into_view_if_needed(timeout=3000)
                box = e.bounding_box() or {}
            elif value.strip():
                m = re.fullmatch(r"\D*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*[x,]\s*(\d+)\D*", value)
                if not m:
                    raise PageError('see: value is empty, or a part of the window as "x,y,WxH"')
                box = dict(zip(("x", "y", "width", "height"), map(int, m.groups()), strict=True))
            x, y = max(0, round(box.get("x", 0))), max(0, round(box.get("y", 0)))
            w, h = (min(end, round(box.get(at, 0) + box.get(size, 0))) - start
                    for end, at, size, start in ((wide, "x", "width", x), (high, "y", "height", y)))
            if w < 2 or h < 2:
                raise PageError("see: nothing of that is in the window")
            all_w, all_h = w, h
            w = min(w, SEE_LONG)
            h = min(h, SEE_LONG, SEE_PX // w)
            shot = tab.screenshot(type="jpeg", quality=70, scale="css", clip={"x": x, "y": y, "width": w, "height": h}, timeout=8_000)
            more = f'; for what is below it give the value "{x},{y + h},{w}x{all_h - h}"' if h < all_h else ""
            more += f'; for what is right of it give the value "{x + w},{y},{all_w - w}x{h}"' if w < all_w else ""
            if n := len(self.web.unseen):
                more += f"; {n} image{'s' * (n > 1)} of this page could not be loaded any more, so a blank place or another picture may be wrong (act_start with picture=true loads them from the start)"
            return bytes(shot), f"{w}x{h} of the {wide}x{high} window, from {x},{y}{more}"
        self.load_pictures()  # they are not loaded until someone looks
        return self.on(take)

    def _just_fetched(self, tab: Any) -> tuple[list[str], list[str]]:
        """The lines of the last file if this is the page that gave it, and those of the other files."""
        just = bool(self.downloads) and self.downloads[-1].get("page") == _without_section(tab.url) and not self._coming and not self._lost
        return (self._download_lines(None, self.downloads[-1:]), self._download_lines(None, self.downloads[-5:-1])) if just else ([], self._download_lines())

    def _download_lines(self, most: int | None = None, files: list[dict[str, Any]] | None = None) -> list[str]:
        """The files of this run as lines of the page: the name, then what it says (``most``: only its first lines)."""
        out: list[str] = []
        for d in self.downloads[-5:] if files is None else files:
            out += [f'Download {json.dumps(d["filename"], ensure_ascii=False)}', f'File size: {d["size_bytes"]} bytes']
            lines = str(d.get("text") or "").split("\n") if d.get("text") else []
            out += [FILE_LINE + x for x in lines[:most]]
            if not lines:
                out.append("(this kind of file has no text to read)")
            elif most is not None and len(lines) > most:
                out.append(f"({len(lines) - most} more lines, further down)")
        out += [f"Download {json.dumps(x, ensure_ascii=False)} has not finished yet" for x in self._coming]
        out += [f"Download {json.dumps(x, ensure_ascii=False)} failed" for x in self._lost[-3:]]
        return out

    def url(self) -> str:
        """Fast lightweight read of the active tab URL (avoids serializing full page innerText/frames)."""
        return str(self.on(lambda tab: tab.url) or "")

    def is_alive(self) -> bool:
        """Whether this tab's browser page is still open and responsive (never silently restarts a lost session)."""
        try:
            if getattr(self.session, "_closed", False):
                return False
            return bool(self.on(lambda tab: not tab.is_closed(), limit=3.0))
        except Exception:  # noqa: BLE001
            return False

    def element_drift(self, el: dict[str, Any], idx: Any, *, live: dict[str, Any] | None = None) -> str:
        """Shift-left target integrity check: detect if [data-compass-i=idx] changed role, name, or card context
        between observe() and act() (e.g., async list reorder with identical buttons)."""
        if live is None:
            try:
                live = self.live_spec(idx)
            except Exception:  # noqa: BLE001
                return ""
        if not live:
            return ""
        old_role, new_role = _low(el.get("role")), _low(live.get("role"))
        input_roles = {"textbox", "searchbox", "combobox"}
        if old_role and new_role and old_role != new_role and not ({old_role, new_role} <= input_roles):
            return f"target role changed from {old_role!r} to {new_role!r}; re-observe before acting"
        old_name, new_name = squash(str(el.get("name") or "")), squash(str(live.get("name") or ""))
        if old_name and new_name and _low(old_name) != _low(new_name):
            # Allow harmless count/state suffix growth, reject disjoint target swap
            old_toks = set(re.findall(r"[^\W\d_]{2,}", _low(old_name)))
            new_toks = set(re.findall(r"[^\W\d_]{2,}", _low(new_name)))
            if old_toks and new_toks and not (old_toks & new_toks):
                return f"target name drifted from {old_name[:60]!r} to {new_name[:60]!r}; re-observe before acting"
        old_near, new_near = squash(str(el.get("near") or "")), squash(str(live.get("near") or ""))
        if old_near and new_near and _low(old_near) != _low(new_near):
            old_nt = set(re.findall(r"[^\W\d_]{2,}", _low(old_near)))
            new_nt = set(re.findall(r"[^\W\d_]{2,}", _low(new_near)))
            # Allow pure additive growth (e.g. a card adding "In cart"), but reject entity swaps
            # where an identifying word vanished and a different word took its place (e.g. "Alpha Seller" -> "Beta Seller").
            if old_nt and new_nt and (old_nt - new_nt) and (new_nt - old_nt) and not self._only_one(el, old_near):
                return f"target context drifted from near {old_near[:60]!r} to {new_near[:60]!r}; re-observe before acting"
        return ""

    def _only_one(self, el: dict[str, Any], near: str) -> bool:
        """The one control of that name, and what stood beside it is still on the page: something else came in between, such
        as the suggestions under a search box."""
        try:
            return len(self.probe({"role": el.get("role"), "name": el.get("name"), "near": "", "cands": []}).get("idx") or []) == 1 and _low(near) in _low(self.state()[1])
        except Exception:  # noqa: BLE001
            return False

    def _adopt(self) -> bool:
        """Move to the newest tab the page opened, if any."""
        if not self._pending:
            return False

        def work(_b):
            new = [p for p in self._pending if not p.is_closed()]
            self._pending.clear()
            if not new:
                return False
            page = new[-1]
            if len(self.downloads) > self._had and page.url in ("", "about:blank"):  # opened only to bring a file: it never shows a page
                with contextlib.suppress(Exception):
                    page.close()
                return False
            try:
                page.wait_for_load_state("domcontentloaded", timeout=15000)
            except Exception:  # noqa: BLE001
                pass
            self._watch(page)
            self.session._tab, self.session._busy = page, _loading(page)
            self.session._sync_tab(page)
            self.session._touched = False  # a new page: nothing on it has been clicked yet
            return True
        return bool(self.session._run(work, limit=ACT_S))

    def _pages(self, tab: Any) -> list:
        return [p for p in tab.context.pages if not p.is_closed()]

    def _frames(self, tab: Any) -> list:
        out = []
        for f in tab.frames[1:]:
            if len(out) >= MAX_FRAMES:
                break
            try:
                # about:blank and about:srcdoc frames are often written by script (a rich text editor)
                if f.is_detached() or not f.url or f.url.startswith(("data:", "javascript:")):
                    continue
                box = f.frame_element().bounding_box()
                if not box or box["width"] < 60 or box["height"] < 40:
                    continue
            except Exception:  # noqa: BLE001
                continue
            out.append(f)
        return out

    def _in(self, tab: Any, sel: str = "", frame: str = "") -> Any:
        """The frame an element lives in: from its spec, its number in the last look, or the mark resolve gave it."""
        if frame:
            return next((f for f in self._frames(tab) if _frame_key(f) == frame), None)
        m = re.search(r'data-compass-i="(\d+)"', sel or "")
        if m:
            return self._idx_frame.get(int(m.group(1))) or tab.main_frame
        m = re.search(r'data-compass-t="(\w+)"', sel or "")
        if m:
            return self._marks.get(m.group(1)) or tab.main_frame
        return tab.main_frame

    def _observe_on(self, tab: Any, *, mark: bool = True) -> dict[str, Any]:
        """Collect an observation on ``tab``. With ``mark=False``, performs a pure read-only snapshot without touching
        ``data-compass-i`` / ``data-compass-v`` DOM attributes, ``self._idx_frame``, or ``self._visual_leases``."""
        obs = tab.evaluate(OBSERVE_JS, [0, self.words, mark])
        held, signs = obs.pop("boxes", []), obs.pop("signs", [])
        if mark:
            self._idx_frame = {}
        nxt = (obs["els"][-1]["i"] + 1) if obs.get("els") else 0
        room = FRAME_ELEMENTS
        framed: list[tuple[Any, str]] = []
        for f in self._frames(tab):
            try:
                sub = f.evaluate(OBSERVE_JS, [nxt, self.words, mark])
            except Exception:  # noqa: BLE001
                continue
            sub["els"] = (sub.get("els") or [])[:room]
            room -= len(sub["els"])
            for e in sub["els"]:
                e["frame"] = _frame_key(f)
                if mark:
                    self._idx_frame[e["i"]] = f
            obs["els"] += sub["els"]
            if sub["els"]:
                nxt = sub["els"][-1]["i"] + 1
            if (sub.get("text") or "").strip():
                framed.append((f, sub["text"][:TEXT_CHARS]))
            held += sub.get("boxes") or []
            signs += sub.get("signs") or []
        if framed:
            obs["text"], on_screen = _with_frames(obs.get("text") or "", framed)
            for ftext in on_screen:
                obs.setdefault("screen", []).extend([ln for ln in _lines(ftext) if len(ln) >= 4][:40])
        says = _sign_lines(signs)  # those about the task come first, like the boxes: a long page is cut at the end
        about = [x for x in says if any(w.startswith(t) or t.startswith(w) for w in self.words for t in re.findall(r"[^\W_]{4,}", _low(x)))][:12]
        obs["text"] = "\n".join([*self._box_lines(held), *about, obs.get("text") or "", *[x for x in says if x not in about][:60]])
        obs["words"] = self.words
        if self.dialogs:
            obs["text"] = (obs.get("text") or "") + "\n" + "\n".join(f"Dialog: {m}" for m in self.dialogs[-3:])
        if self.downloads or self._coming or self._lost:
            # A long page is cut at the end. On the page that gave the file, the file is what matters; on a later one only its first lines come first
            own, older = self._just_fetched(tab)
            obs["text"] = "\n".join([*(own or self._download_lines(6)), obs.get("text") or "", *older])
            obs["downloads"] = [
                {k: d.get(k) for k in ("filename", "size_bytes", "sha256", "lines")}
                for d in self.downloads[-5:]
            ]
        if mark and self._read_to == ("", 0) and "#" in tab.url and tab.url != self._at_section:  # just opened at a section: it is read from there
            self._at_section = tab.url
            with contextlib.suppress(Exception):
                self._read_to = tuple(tab.locator("html").evaluate(SECTION_JS) or ("", 0))
        obs["reading"] = self._read_to
        pages = self._pages(tab)
        if len(pages) > 1:
            obs["tabs"] = [{"i": n, "url": p.url[:120], "current": p == tab} for n, p in enumerate(pages)]
        if mark:
            vp = obs.get("viewport") or {}
            self._visual_leases = [
                VisualLease(
                    url=str(obs.get("url") or ""),
                    viewport_w=int(vp.get("width") or 0),
                    viewport_h=int(vp.get("height") or 0),
                    scroll_x=float(vp.get("scroll_x") or 0.0),
                    scroll_y=float(vp.get("scroll_y") or 0.0),
                    region_rect=(float(v["x"]), float(v["y"]), float(v["width"]), float(v["height"])),
                    selector=str(v.get("selector") or ""),
                    dom_count=int(vp.get("dom_count") or 0),
                    label=str(v.get("label") or ""),
                )
                for v in (obs.get("visuals") or [])
            ]
        return obs

    def observe(self) -> dict[str, Any]:
        self._adopt()
        return self._reading(lambda tab: self._observe_on(tab, mark=True))

    def observe_readonly(self) -> dict[str, Any]:
        """Pure read-only observation (no DOM marking, frame-map mutation, MEND_JS injection, or visual-lease updates)."""
        return self.on(lambda tab: self._observe_on(tab, mark=False))

    def _box_lines(self, held: list) -> list[str]:
        """What the text boxes hold, as lines of the page: ``Box "Result": SGk=``. Not what this run typed itself, which a
        box nobody can type in never is: a slope of 2 is a result although 2 was also one of the numbers typed."""
        return [f"Box {json.dumps(squash(name), ensure_ascii=False)}: {squash(value)}" for name, value, fixed in held
                if fixed or _low(value) not in self._entered]

    def _reading(self, work: Callable[[Any], Any]) -> Any:
        """Read the page; if it is replaced in the middle of that, read the new one."""
        def careful(tab):
            try:
                return work(tab)
            except (TypeError, AttributeError):  # nothing came back: see MEND_JS
                if not tab.evaluate(MEND_JS):
                    raise
                return work(tab)
            except Exception as exc:  # noqa: BLE001
                if "context was destroyed" not in str(exc):
                    raise
                tab.wait_for_load_state("domcontentloaded", timeout=5000)
                return work(tab)
        return self.on(careful)

    def state(self) -> tuple[str, str]:
        def work(tab):
            url, text, held, signs = tab.evaluate(STATE_JS)
            framed: list[tuple[Any, str]] = []
            for f in self._frames(tab):
                try:
                    _, more, sub, says = f.evaluate(STATE_JS)
                except Exception:  # noqa: BLE001
                    continue
                if more and more.strip():
                    framed.append((f, more))
                held += sub
                signs += says
            parts = self._box_lines(held) + [_with_frames(text, framed)[0]] + _sign_lines(signs)
            parts += [f"Dialog: {m}" for m in self.dialogs]
            own, older = self._just_fetched(tab)
            return url, "\n".join(x for x in [*own, *parts, *older] if x)
        return self._reading(work)

    def probe(self, spec: dict) -> dict:
        def work(tab):
            fr = self._in(tab, frame=spec.get("frame") or "")
            return fr.evaluate(PROBE_JS, spec) if fr is not None else {"idx": [], "how": "no-frame"}
        return self.on(work)

    def refind(self, spec: dict, idx: Any) -> bool:
        """Give the number back to an element the page drew again (a search box that wakes up when typed in), if exactly
        one on the page is like it."""
        got = self.resolve(spec)
        boxes = ("textbox", "searchbox", "combobox")  # a search box may come back as one with suggestions
        for role in boxes if spec.get("role") in boxes and not got.get("ok") else ():
            got = self.resolve({**spec, "role": role, "cands": [], "near": ""})
            if got.get("ok"):
                break
        if not got.get("ok") or got.get("n") != 1 or got.get("how") not in ("css", "name", "no-near"):
            return False
        return self._number(got["sel"], idx)

    def renumber(self, spec: dict, idx: Any) -> bool:
        """The same for a saved element that is looked for as on a repeat."""
        got = self.resolve(spec)
        return bool(got.get("ok")) and self._number(got["sel"], idx)

    def _number(self, sel: str, idx: Any) -> bool:
        return bool(self.on(lambda tab: self._in(tab, sel).evaluate(  # the page may have drawn it again since it was found
            "([s, i]) => {" + DEEP_JS + "const e = allDeep(document, s)[0]; if (e) e.setAttribute('data-compass-i', i); return !!e; }", [sel, str(idx)])))

    def count(self, sel: str) -> int:
        return self.on(lambda tab: self._in(tab, sel).locator(sel).count())

    def resolve(self, spec: dict) -> dict:
        mark = secrets.token_hex(4)

        def work(tab):
            fr = self._in(tab, frame=spec.get("frame") or "")
            if fr is None:
                return {"n": 0, "how": "no-frame", "ok": False}
            self._marks[mark] = fr
            return fr.evaluate(RESOLVE_JS, [spec, mark])
        got = self.on(work)
        got["sel"] = f'[data-compass-t="{mark}"]'
        return got

    def focused(self, value: str) -> bool:
        """Is the cursor in a box that holds ``value``?"""
        return bool(value) and bool(self.on(lambda tab: tab.evaluate(FOCUSED_JS, value)))

    def fresh_offers(self, value: str) -> None:
        """Waits until what a box offers goes by what was typed there. A page whose script came late never heard of it: then
        the last letter is typed once more."""
        def work(tab):
            for left in (2, 1, 0):
                end = time.monotonic() + 1.1
                while tab.evaluate(STALE_JS, value):
                    if time.monotonic() > end:
                        break
                    tab.wait_for_timeout(60)
                else:
                    return
                if left:
                    tab.keyboard.press("End")
                    tab.keyboard.press("Backspace")
                    tab.keyboard.type(value[-1])
        if value and len(value) < 80:
            with contextlib.suppress(Exception):
                self.on(work)

    def ready(self) -> None:
        """Following a saved route: before a control of a page just opened is used, let the page's own scripts take hold."""
        def work(tab):
            with contextlib.suppress(Exception):
                tab.wait_for_load_state("load", timeout=1500)
        here = _path_key(self.nav_log[-1] if self.nav_log else "")
        if self.brisk and self._ready_at != here:
            self.on(work)
            self._ready_at = here

    def wait_loaded(self, most_s: float = 5.0) -> None:
        """Until the page and all its scripts are there."""
        def work(tab):
            with contextlib.suppress(Exception):
                tab.wait_for_load_state("load", timeout=most_s * 1000)
        self.on(work)

    def covered(self, sel: str) -> str:
        """What lies over the element at ``sel``, or "" when a person could click it."""
        try:
            return str(self.on(lambda tab: self._of(self._in(tab, sel).locator(sel).first, OVER_JS)) or "")
        except Exception:  # noqa: BLE001 - it is gone: say it cannot be reached
            return "?"

    def loading(self) -> bool:
        """Is the page still waiting for anything it asked for?"""
        busy = getattr(self.session, "_busy", None)
        return bool(busy and busy.loading(""))

    def settle(self, most_s: float = 4.0, quiet_ms: int = 250, on_still: Callable[[dict[str, Any]], None] | None = None) -> None:
        busy = getattr(self.session, "_busy", None)

        def work(tab):
            try:
                tab.wait_for_load_state("domcontentloaded", timeout=int(most_s * 1000))
            except Exception:  # noqa: BLE001
                pass
            end = time.monotonic() + most_s
            last, since, text_since = None, time.monotonic(), time.monotonic()
            begun = since
            speculated = False
            site = registrable(urlsplit(tab.url).hostname or "")
            brisk = self.brisk  # a saved step is checked by what it did, and the next one waits for its element
            while time.monotonic() < end or busy is not None and busy.leaving():
                try:
                    now_sig = tab.evaluate("() => {" + WRITES_JS + DEEP_JS + "const b = document.body, r = b ? rootsIn(b) : []; return [location.href, "
                                           "(b ? b.innerText.length : 0) + r.reduce((n, x) => n + rootText(x).length, 0), "
                                           "(b ? b.getElementsByTagName('*').length : 0) + r.reduce((n, x) => n + x.querySelectorAll('*').length, 0), "
                                           "performance.timeOrigin, !!b && [...b.querySelectorAll('a[href],button,input:not([type=hidden])')].some(e => e.getClientRects().length > 0), "
                                           "window.__compassPlain === true]; }")
                except Exception:  # noqa: BLE001 - navigating
                    now_sig = None
                t = time.monotonic()
                # Document requests aren't members of the fetch/XHR set.
                leaving = busy is not None and busy.leaving()
                plain = (now_sig and now_sig.pop() and busy is not None and not busy and not leaving
                         and not self._pending and not self.session.refresh)
                if now_sig is None or last is None or now_sig[:2] != last[:2]:
                    text_since = t
                if now_sig != last:
                    last, since = now_sig, t
                still = t - text_since  # what can be read; adverts keep drawing boxes around it for ever
                was = self._was  # another view of the same document, with most of the text gone: the new one is on its way
                bare = was and now_sig and now_sig[3] == was[3] and now_sig[0].partition("#")[0] != was[0].partition("#")[0] and now_sig[1] < was[1] / 3
                empty = now_sig and now_sig[1] < 20 and not (plain and now_sig[1]) and not self.downloads and not (now_sig[4] and (brisk or still > 0.8))
                if (now_sig is None or empty or bare and still < 1.2 and not brisk) and still < 2.5 and t - begun < 3.0:
                    pass  # as when the page is blank
                elif leaving:
                    pass  # the site has not answered yet
                elif busy and still < (0.3 if brisk else 2.5) and busy.loading("" if still < 1.5 else site):
                    if on_still is not None and not speculated and still >= STILL_S and not self._pending:
                        speculated = True
                        with contextlib.suppress(Exception):
                            on_still(self._observe_on(tab, mark=False))
                elif (t - since) * 1000 >= quiet_ms or still * 1000 >= max(300 if brisk else 700, quiet_ms) or (
                        plain and (not was or was[3] != now_sig[3] or t > since)):
                    self._was = now_sig or self._was
                    return str(now_sig[0]) if now_sig else str(tab.url or "")
                elif on_still is not None and not speculated and still >= STILL_S and not self._pending:
                    speculated = True
                    with contextlib.suppress(Exception):
                        on_still(self._observe_on(tab, mark=False))
                tab.wait_for_timeout(16 if plain else 50)
            return str(tab.url or "")
        cur_u = self.on(work)
        if cur_u and (not self.nav_log or self.nav_log[-1] != cur_u):
            self.nav_log.append(cur_u)

    def catch_up(self, most_s: float = 8.0) -> None:
        """Let the data come in that the page still waits for, before what it shows is taken as proof: the price of the last visit
        may stand there until then. What the page asked for since the last look has waited for this program, however long that was."""
        busy = getattr(self.session, "_busy", None)
        if busy is None:
            return

        def work(tab):
            begun = time.monotonic()
            with contextlib.suppress(Exception):  # another page is coming
                tab.evaluate("0")  # now it is known what the page has asked for and got meanwhile
            site, idle = registrable(urlsplit(tab.url).hostname or ""), begun - 1
            while (now := time.monotonic()) < begun + most_s:
                if busy.leaving() or busy.on_its_way("" if now - begun < 1.5 else site):
                    idle = now
                elif now - idle >= 0.2:  # nothing was asked for, or the page has had time to show it
                    return
                tab.wait_for_timeout(50)
        self.on(work)

    @staticmethod
    def _of(loc: Any, script: str, arg: Any = None) -> Any:
        """Ask a control something before touching it. It is there now or it is gone: the driver would wait 30 s for it."""
        try:
            return loc.evaluate(script, arg, timeout=1000)
        except Exception as exc:  # noqa: BLE001
            if type(exc).__name__ != "TimeoutError":
                raise
            if loc.count():
                return loc.evaluate(script, arg, timeout=8000)  # it is there; the page was busy
            raise Gone("the element is gone from the page") from None

    def stops(self, request: Any) -> bool:
        """With sends allowed: is this one that is asked about first, and nobody has been?"""
        method, path = request.method.upper(), urlsplit(request.url).path
        if method in ("HEAD", "OPTIONS") or self.cleared and not (self._waits and time.monotonic() - self._since > YES_S):
            return False
        by_step = method != "GET" and self.web._acted
        if by_step and self._link and not _STATISTICS.search(path) and (not _SEARCHY.search(path) or _also_acts(request)):
            return True  # a link with the name of a commit sends something
        return commits_request(method, request.url, request.is_navigation_request(), by_step)

    def _ask(self, verb: str, sel: str, value: str, cleared: bool) -> None:
        """Note what a step commits or discloses, preview exact form/file state, bind a single-use approval token,
        and invalidate immediately if live page values drift between approval and execution."""
        self._unasked.clear()
        self.committed = ""
        self._waits = verb in ("wait", "scroll")
        if self._waits:  # what was said yes to may still be on its way ("Deleted. Undo"): see `stops`
            self._link = False
            return
        self.cleared, self._link, self._control = cleared, False, ""
        if verb == "upload":
            meta = attachment_metadata(value)
            self.committed = "disclose a local file"
            if self.confirm is not None and not cleared:
                preview = capture_commit_preview(
                    self, action="upload", effect=self.committed, sel=sel,
                    control=meta["name"], account=self.account, attachments=[meta],
                )
                self._confirmed_bound(preview, sel=sel, attachments=[meta])
            return
        if verb == "goto" and self.confirm is not None and not cleared and commits_request("GET", str(value), True):  # asked before the page it is on is left
            self._confirmed({"action": verb, "why": "the address does something by being opened", "control": str(value)[:300], "page": self.url(), "dialog": ""})
        if verb not in ("click", "press", "click_at", "double_click"):
            return
        if verb == "click_at":
            about = self._at_point(value)
        elif sel:
            about = self.on(lambda tab: self._of(self._in(tab, sel).locator(sel).first, STAKES_JS))
        else:
            about = self.on(lambda tab: tab.evaluate(f"() => ({STAKES_JS})({ACTIVE_JS})"))
        about["button"] = about.get("button") or about.get("part") and named_commit(str(about.get("name") or ""))
        self.committed = commits("click" if verb != "press" else verb, value, about)
        self._control = squash(str(about.get("name") if verb != "press" or about.get("button") else about.get("submit") or about.get("field") or ""))[:80]
        self._link = bool(about.get("link")) and named_commit(self._control)
        if self.committed and self.confirm is not None and not cleared:
            preview = capture_commit_preview(
                self, action=verb, effect=self.committed, sel=sel,
                control=self._control, account=self.account, attachments=self.attachments,
            )
            about_dict = preview.to_dict()
            if about.get("box") and not about_dict.get("dialog"):
                about_dict["dialog"] = squash(str(about.get("box") or ""))[:300]
            self._confirmed_bound(preview, about_dict=about_dict, sel=sel, attachments=self.attachments)

    def _at_point(self, value: str) -> dict:
        """What a click at a place would hit. Only the drawing itself: a control over it has a number to be clicked by."""
        try:
            x, y = parse_xy(value)
        except VisualError as exc:
            raise PageError(str(exc)) from None
        lease = next((ls for ls in self._visual_leases if ls.contains(x, y)), None)
        if lease is None:
            raise PageError(f"click_at({x:.1f}, {y:.1f}) is out_of_bounds: not inside any observed visual region")
        about = self.on(lambda tab: tab.evaluate(
            f"([x, y, sel]) => {{ const e = document.elementFromPoint(x, y), v = document.querySelector(sel);"
            f" return e && v && (e === v || v.contains(e)) ? ({STAKES_JS})(e) : null; }}", [x, y, lease.selector]))
        if about is None:
            raise PageError("click_at: something else covers that place; use its element number")
        return about

    def _confirmed(self, about: dict[str, Any]) -> None:
        if not self.confirm(about):
            raise NeedsConfirm(about)
        self.cleared = True

    def _confirmed_bound(
        self,
        preview: Any,
        *,
        about_dict: dict[str, Any] | None = None,
        sel: str = "",
        attachments: list[dict[str, Any]] | None = None,
        said: str = "",
    ) -> None:
        """``said``: what the page asked or tried to send, which is no longer to be seen on it."""
        payload = about_dict if about_dict is not None else preview.to_dict()
        if not self.confirm(payload):
            raise NeedsConfirm(payload)
        token = ApprovalToken(preview=preview)
        live = capture_commit_preview(
            self,
            action=preview.action,
            effect=preview.effect,
            sel=sel,
            control=preview.control,
            account=self.account,
            attachments=attachments,
        )
        try:
            token.consume(replace(live, dialog=said) if said else live)
        except ApprovalError as exc:
            drifted_about = {
                **live.to_dict(),
                "why": f"approval invalidated due to drift ({exc.code})",
                "drifted": exc.diff,
                "approved_digest": token.binding_digest,
            }
            raise NeedsConfirm(drifted_about) from None
        self.cleared = True

    def _purpose(self, verb: str, sel: str, value: str) -> str:
        """What the page may post for this step when sending was not allowed: see ``compass.guards.purpose``."""
        web = self.session._web
        self.only_asks = web._does = False
        account = self.committed or getattr(web, "_state", None) or getattr(web, "basic", None)
        if account:
            return ""  # in someone's account, where a setting may save itself
        if verb in ("goto", "scroll", "hover", "back", "wait", "switch_tab", "close_tab"):
            return "looks"
        if verb not in ("click", "press", "fill", "choose", "check", "uncheck") or not sel and verb != "press":
            return ""
        try:
            about = self.on(lambda tab: self._of(self._in(tab, sel).locator(sel).first, PURPOSE_JS) if sel else tab.evaluate(f"() => ({PURPOSE_JS})({ACTIVE_JS})"))
        except Gone:
            raise
        except Exception:  # noqa: BLE001 - when in doubt, sending needs a yes
            return ""
        web._does = verb in ("click", "press") and bool(DOES_FOR_YOU.match(str(about.get("name") or ""))) and not about.get("cookies")
        what = purpose(verb, str(value or ""), about, bool(DISMISS.search(str(about.get("name") or ""))))
        # a list that posts when something is chosen in it may be a setting: only a box to search in just asks
        self.only_asks = bool(what) and (verb in ("click", "press") or bool(about.get("search")))  # "Calculate", "Search", a link: what is posted is a question or a count of visitors, and may be posted again
        if web._sends_nothing:  # what an answered cookie notice or a link posts is dropped, all else stops the step
            return "looks" if what == "looks" or what and about.get("cookies") else ""
        if what == "asks" and not self.only_asks:
            return ""  # a list/box that posts on change may save a setting; only a search box just asks
        return "" if web._approved else what

    def act(self, verb: str, sel: str, value: str = "", sel2: str = "", *, cleared: bool = False, calendar: str = "",
            on_still: Callable[[dict[str, Any]], None] | None = None) -> None:
        """Do one step. ``sel2``: where a drag drops. ``cleared``: someone already said yes to what it commits to."""
        s = self.session
        self._stepped = self._stepped or verb not in ("wait", "scroll")
        if verb == "press":
            value = _key(value)  # before anything asks what the key does
        if verb == "scroll" and not sel:
            to = "" if _low(value) in ("", "down", "up") else squash(value)
            (was, n), on, by = self._read_to[:2], sum(self._read_to[2:]), -1 if _low(value) == "up" else 1
            if was and not to:  # on from the section it went to
                self._read_to = (was, n, on + by)
            else:
                self._read_to = (to, max(0, (n if was == to else 0) + by))
        elif verb not in ("wait", "hover"):
            self._read_to = ("", 0)
            if verb == "goto":
                self._at_section = ""
            if verb == "click" and sel and not self.brisk:  # a link to a section of the same page: it is read from there
                with contextlib.suppress(Exception):
                    self._read_to = tuple(self.on(lambda tab: self._of(self._in(tab, sel).locator(sel).first, SECTION_JS)) or ("", 0))
        self._ask(verb, sel, value, cleared)
        if not self._waits:
            self._since = time.monotonic()
        self._had = len(self.downloads)
        self._say = str(value or "") if verb == "click" else ""
        self.chose_in = ""
        if verb == "fill":
            self._entered.add(_low(value))
            self._typed = str(value or "")
        elif verb == "press" and re.fullmatch(r"enter", str(value or "Enter"), re.I):
            self.fresh_offers(self._typed)  # Enter takes the first of them
        s._web._acted, s._web._step = True, self._purpose(verb, sel, value)
        s._touched = True
        if getattr(s, "_busy", None) is not None:
            s._busy.again.clear()  # what the step makes the page ask for again is no listening
        offers = False
        opens: list[bool] = []
        comes: list[tuple[int, str]] = []  # the link is to a file: how many there were, and the page it stands on

        def open_link(to: str) -> None:  # the address behind a link that cannot be reached, under the same rules as any other
            s._web._allowed(to)
            if (getattr(s._web, "_state", None) or getattr(s._web, "basic", None)) and site_of(to) != site_of(self.start_url):
                raise PageError("signed in, only addresses on this site can be opened")
            opens.clear()  # it comes in this tab
            s._tab.goto(to, wait_until="domcontentloaded", timeout=25000)

        def work(tab):
            loc = self._in(tab, sel).locator(sel).first if sel else None
            with contextlib.suppress(Exception):
                (self._in(tab, sel) if sel else tab).evaluate(WATCH_JS)
            if verb == "click":
                new_tab, file = self._of(loc, LEADS_JS)
                if new_tab:
                    opens.append(True)
                if file:
                    comes.append((len(self.downloads), tab.url))
                if self._of(loc, COVERED_JS):
                    loc.evaluate_handle(ITS_LABEL).as_element().click(timeout=3000)
                else:
                    self._click(loc, open_link)
            elif verb == "double_click":
                loc.dblclick(timeout=6000)
            elif verb == "right_click":
                loc.click(button="right", timeout=6000)
            elif verb == "fill" and self._of(loc, SLIDER_JS):
                self._slide(loc, str(value))
            elif verb == "fill" and (days := _days(value)) and (calendar or self._of(loc, NO_TYPING_JS)):
                from compass.calendars import pick_day
                self.day_in = sel
                if why := pick_day(self._in(tab, sel), loc, days[0], tab.wait_for_timeout, calendar != "open"):
                    raise PageError(why)
                if days[1:] and (why := pick_day(self._in(tab, sel), loc, days[1], tab.wait_for_timeout, False)):
                    raise PageError(f"it took {days[0].isoformat()}, but not {days[1].isoformat()} as the second day: " + why.replace("opens", "is open"))
            elif verb == "fill" and (parts := self._of(loc, PARTS_JS)):
                self._fill_parts(self._in(tab, sel), parts, str(value))
                self.chose_in = sel
            elif verb == "fill" and (code := re.sub(r"[\s-]", "", str(value))) and self._of(loc, ROW_JS, len(code)):
                self._fill_row(loc, code)
                self.chose_in = sel
            elif verb == "fill":
                try:
                    raw_val = str(value)
                    if len(raw_val) > 1 and raw_val[0] in "$£€¥" and re.fullmatch(r"\d[\d.,]*", raw_val[1:].strip()):
                        lbl = self._of(loc, "e => (e.getAttribute('aria-label') || (e.labels && e.labels[0] ? e.labels[0].innerText : '') || '').trim()") or ""
                        if lbl == raw_val[0]:
                            raw_val = raw_val[1:].strip()
                    nonlocal offers
                    input_type, offers = self._of(loc, FIELD_JS)
                    typed = as_field(input_type, raw_val)
                except ValueError as exc:
                    raise PageError(str(exc)) from None
                keys = contextlib.suppress(Exception)  # fill types no keys: pages that wait for one would not notice
                with keys:
                    loc.dispatch_event("keydown", timeout=1000)
                try:
                    loc.fill(typed, timeout=6000)
                except Exception as exc:
                    if "Element is not an <input>" not in str(exc):
                        raise
                    raise PageError("nothing can be typed into it: choose from it, or click it and look for a box") from None
                with keys:
                    loc.dispatch_event("keyup", timeout=1000)
                if typed and len(typed) < 80 and loc.count() and self._of(loc, REFUSED_JS, typed):  # a mask that goes by the keys
                    loc.click(timeout=2000)
                    loc.press("ControlOrMeta+a", timeout=1000)
                    loc.press("Delete", timeout=1000)
                    loc.page.keyboard.type(typed, delay=15)
            elif verb == "choose" and self._of(loc, "e => e.tagName !== 'SELECT'"):
                from compass.lists import pick_option
                if why := pick_option(self._in(tab, sel), loc, str(value), tab.wait_for_timeout,
                                      lambda option: commits("click", "", self._of(option, STAKES_JS)), self.begins):
                    raise PageError(why)
                self.chose_in = sel
            elif verb == "choose":
                kept, texts = self._of(loc, CHOICES_JS)
                months = lists_months([text for text, _ in texts])
                code = is_code(value, [text for text, _ in texts])
                same = next((at for fits in (lambda x, own: x == str(value), lambda x, own: _low(x) == _low(value), lambda x, own: own == str(value), lambda x, own: _low(own) == _low(value),
                                             lambda x, own: not code and same_option(x, value, months)) if (at := [n for n, o in enumerate(texts) if fits(*o)])), [])
                if len(same) == 1:
                    loc.select_option(index=[*kept, same[0]] if kept else same[0], timeout=3000)
                elif kept or len(texts) > 1 and not (getattr(self.session, "_busy", None) and self.session._busy.loading()):
                    raise PageError(f"no single option is called {str(value)[:60]!r}")
                else:  # options may still be on their way
                    loc.select_option(str(value), timeout=3000)
            elif verb in ("check", "uncheck"):
                want = verb == "check"
                if self._of(loc, COVERED_JS):  # a styled box drawn over the real one: click its label, as a person would
                    if loc.is_checked() != want:
                        loc.evaluate_handle(ITS_LABEL).as_element().click(timeout=3000)
                else:
                    try:
                        loc.set_checked(want, timeout=2500)
                    except Exception:  # noqa: BLE001 - pages that redraw the box on change fail Playwright's own re-check
                        if loc.count() and loc.is_checked() != want:  # gone means it was clicked and redrawn: never click twice
                            loc.click(timeout=3000)
            elif verb == "press":
                if loc is not None:
                    if re.fullmatch(r"enter", str(value or "Enter"), re.I) and "frame" not in str(sel) and loc.evaluate(WAY_OUT_JS, NOTICE_EL, timeout=1000):
                        raise PageError("covered by a cookie notice: close that first")  # many pages do nothing until it is answered
                    loc.press(str(value or "Enter"), timeout=6000)
                else:
                    tab.keyboard.press(str(value or "Enter"))
            elif verb == "goto":
                s._web._allowed(str(value))
                if (getattr(s._web, "_state", None) or getattr(s._web, "basic", None)) and site_of(str(value)) != site_of(self.start_url):
                    raise PageError("signed in, only addresses on this site can be opened")  # an address can carry data out
                got = len(self.downloads)
                try:
                    tab.goto(str(value), wait_until="domcontentloaded", timeout=25000)
                except Exception as exc:  # noqa: BLE001
                    if s._refusals:
                        return  # it was held back: see below
                    if "Download is starting" not in str(exc):
                        raise
                    end = time.monotonic() + 15.0  # the address is a file (a PDF, a spreadsheet)
                    while len(self.downloads) == got and time.monotonic() < end:
                        tab.wait_for_timeout(100)
            elif verb == "hover":
                loc.hover(timeout=6000)
            elif verb == "scroll":
                if loc is not None:
                    loc.scroll_into_view_if_needed(timeout=4000)
                elif _low(value) in ("", "down", "up"):
                    h = (tab.viewport_size or {}).get("height") or 900
                    tab.mouse.move(640, min(400, h // 2))
                    tab.mouse.wheel(0, -0.8 * h if _low(value) == "up" else 0.8 * h)
                elif (at := tab.get_by_text(str(value))).count() or not any(_low(value) in _low(d.get("text")) for d in self.downloads):  # to the text
                    seen = at.locator("visible=true")  # a closed list may say it first
                    (seen if seen.count() else at).first.scroll_into_view_if_needed(timeout=4000)
            elif verb == "back":
                if tab.evaluate("history.length") < 2:
                    here = self._pages(tab)
                    raise PageError("this tab has no page before this one" + ("; the page that opened it is in another tab: switch_tab" if len(here) > 1 else ""))
                tab.go_back(wait_until="domcontentloaded", timeout=15000)
            elif verb in ("switch_tab", "close_tab"):
                pages = self._pages(tab)
                if verb == "close_tab":
                    if len(pages) < 2:
                        raise PageError("this is the only tab")
                    tab.close()
                    pages = self._pages(tab)
                    page = pages[-1]
                else:
                    n = int(str(value).strip() or -1)
                    if not 0 <= n < len(pages):
                        raise PageError(f"no tab {value!r}; there are {len(pages)}")
                    page = pages[n]
                page.bring_to_front()
                s._tab, s._busy = page, _loading(page)
                s._sync_tab(page)
            elif verb == "upload":
                if self._of(loc, "e => e.tagName === 'INPUT' && e.type === 'file'"):
                    loc.set_input_files(str(value), timeout=6000)
                else:  # a styled button: the real file box is hidden and opens when the button is clicked
                    try:
                        with tab.expect_file_chooser(timeout=3000) as box:
                            self._click(loc)
                    except PageError:
                        raise
                    except Exception:  # noqa: BLE001
                        raise PageError("no file box opened: this is not a button that takes a file") from None
                    box.value.set_files(str(value), timeout=6000)
                self.attachments.append(attachment_metadata(value))
            elif verb == "drag":
                loc.drag_to(self._in(tab, sel2).locator(sel2).first, timeout=6000)
            elif verb == "wait":
                tab.wait_for_timeout(min(5.0, max(0.2, float(value or 1))) * 1000)
            elif verb == "click_at":
                raise PageError("click_at must run through lease-verified path")
            else:
                raise PageError(f"unknown step {verb!r}")
        if verb == "click_at":
            try:
                x, y = parse_xy(value)
                lease = next((ls for ls in self._visual_leases if ls.contains(x, y)), None)
                if lease is None:
                    raise VisualError(
                        "out_of_bounds",
                        f"click_at({x:.1f}, {y:.1f}) is not inside any observed visual region",
                    )
                click_at_with_lease(self, x, y, lease=lease, require_change=True)
            except VisualError as exc:
                raise PageError(str(exc)) from None
        else:
            try:
                self.on(work, ACT_S)
            except (PageError, Gone):
                raise
            except Exception as exc:
                over = verb in ("fill", "choose", "check", "uncheck", "hover", "double_click") and "intercepts pointer events" in str(exc) and self.on(
                    lambda tab: self._of(self._in(tab, sel).locator(sel).first, OVER_JS))
                if over:
                    raise PageError(_covered(over)) from None
                raise
            end_offers = time.monotonic() + 0.4
            self.settle(quiet_ms=120 if verb in ("fill", "choose") else 250,
                        on_still=on_still if not (opens or comes or self._pending) else None)
            if offers and time.monotonic() < end_offers:
                with contextlib.suppress(Exception):
                    self.on(lambda tab: self._in(tab, sel).evaluate(OFFERS_JS, (end_offers - time.monotonic()) * 1000))
        end = time.monotonic() + 3.0
        while opens and not self._pending and time.monotonic() < end:  # a link to a new tab: the tab may take a moment
            self.on(lambda tab: tab.wait_for_timeout(100))
        while comes and len(self.downloads) == comes[0][0] and not self._pending and time.monotonic() < end and self.url() == comes[0][1]:
            self.on(lambda tab: tab.wait_for_timeout(50))  # so may a file
        if self._coming:
            self.arrived()
        if self._adopt():  # the step opened a tab: carry on there
            self.settle()
        why, what = "", ""
        try:
            s._refused()  # raises NeedsApproval when the step tried to send something unapproved
        except NeedsApproval as exc:
            if self.confirm is None:
                raise
            why, what = "the request looks like a purchase, payment or deletion", str(exc).rpartition(": ")[2][:200]
        if self._unasked:
            why, what = "the page asks first", self._unasked[-1]
        if why:  # it was held back, so nothing has happened yet: with a yes the step is done again
            preview = None
            with contextlib.suppress(Exception):  # the control may be gone: then the yes is to its name and what the page said
                preview = replace(capture_commit_preview(self, action=verb, effect=why, sel=sel, control=self._control, account=self.account,
                                                         attachments=self.attachments), dialog=what)
            if preview is None:
                self._confirmed({"action": verb, "why": why, "control": self._control, "page": self.on(lambda tab: tab.url), "dialog": what})
            else:
                self._confirmed_bound(preview, sel=sel, attachments=self.attachments, said=what)
            self.act(verb, sel, value, sel2, cleared=True)

    @staticmethod
    def _slide(loc: Any, value: str) -> None:
        """Move a slider that is no input box to ``value``, with the arrow keys as its users do."""
        now = lambda: float(loc.get_attribute("aria-valuenow", timeout=1000) or "nan")  # noqa: E731
        try:
            want, at = float(value.replace(",", "").rstrip("% ")), now()
        except ValueError:
            raise PageError(f"a slider takes a number, not {value[:40]!r}") from None
        for _ in range(400):
            if at == want:
                return
            loc.press("ArrowRight" if want > at else "ArrowLeft", timeout=1000)
            was, at = at, now()
            if at == was:
                raise PageError(f"the slider stays at {at:g}")
            if (was < want < at) or (at < want < was):
                raise PageError(f"the slider goes from {was:g} to {at:g} and has no {want:g}")
        raise PageError(f"the slider only got to {at:g}")

    @staticmethod
    def _fill_row(loc: Any, code: str) -> None:
        """Type a code into boxes that take a figure (or a few) each, whether or not the page goes on to the next one itself."""
        put = """(e, code) => { const n = e.maxLength, all = [...document.querySelectorAll('input')], at = all.filter(x => x.getClientRects().length && x.maxLength === n);
          return at.slice(at.indexOf(e), at.indexOf(e) + Math.ceil(code.length / n)).map(x => x.value).join('') === code; }"""
        loc.click(timeout=4000)
        loc.fill("", timeout=2000)
        loc.page.keyboard.type(code, delay=15)
        if loc.count() and not loc.evaluate(put, code):
            step = loc.evaluate("e => e.maxLength")
            box = loc
            for i in range(0, len(code), step):
                box.fill(code[i:i + step], timeout=2000)
                box = box.locator(f"xpath=following::input[@maxlength='{step}'][1]")
            if not loc.evaluate(put, code):
                raise PageError("the boxes did not take the whole code")

    @staticmethod
    def _fill_parts(frame: Any, parts: list, value: str) -> None:
        """Type a date or a time into a box that has a little box for each part of it."""
        has = [part for part, _ in parts]
        kind = ("datetime-local" if "hour" in has else "date" if "day" in has else "month") if "month" in has else "time"
        try:
            told = as_field(kind, value)
        except ValueError as exc:
            raise PageError(str(exc)) from None
        m = re.fullmatch(r"(?:(\d{4})-(\d\d)(?:-(\d\d))?)?T?(?:(\d\d):(\d\d)(?::(\d\d))?)?", told)
        if not m or not m[0]:
            raise PageError(f"{value[:40]!r} is not the {'time' if kind == 'time' else 'date'} this box takes")
        want = {k: int(v or 0) for k, v in zip(("year", "month", "day", "hour", "minute", "second"), m.groups())}
        if "half" in has:
            want.update(half=want["hour"] // 12, hour=want["hour"] % 12 or 12)
        box = lambda n: frame.locator(f'[data-compass-part="{n}"]').first  # noqa: E731
        now = lambda n: box(n).evaluate("e => [e.getAttribute('aria-valuenow'), e.innerText]", timeout=1500)  # noqa: E731
        page = box(0).page
        for n, part in enumerate(has):
            box(n).click(timeout=4000)
            if part == "half":
                if now(n)[0] != str(want[part]):
                    page.keyboard.type("ap"[want[part]])
                if now(n)[0] not in (None, str(want[part])):  # it may go by letters of another language
                    page.keyboard.press("ArrowUp")
            else:
                page.keyboard.type(f"{want[part]:0{4 if part == 'year' else 2}d}", delay=20)
            page.wait_for_timeout(40)
        page.keyboard.press("Tab")
        page.wait_for_timeout(80)
        got = [now(n) for n in range(len(has))]
        if any(have is not None and int(float(have)) != want[part] and not (part == "hour" and int(float(have)) % 12 == want[part] % 12)
               for part, (have, _) in zip(has, got)):
            raise PageError(f"the box now shows {' '.join(shown for _, shown in got)!r}")

    @staticmethod
    def _click(loc: Any, go: Callable[[str], None] | None = None, most_ms: int = 1500) -> None:
        """Click, and say soon what is in the way (a cookie wall) instead of waiting for it to go."""
        page = loc.page
        before = page.url
        behind = "e => { const a = e.closest('a[href]'); return a && !['', '_self'].includes(a.target) ? '' : a ? a.href : ''; }"
        if go:
            try:
                loc.wait_for(state="visible", timeout=300)
            except Exception:  # noqa: BLE001 - in a closed menu
                to = ""
                with contextlib.suppress(Exception):
                    to = loc.evaluate(behind, timeout=500)
                if to.startswith("http") and to.partition("#")[0] != before.partition("#")[0]:
                    go(to)
                    return
        try:
            loc.click(timeout=most_ms)
        except Exception as exc:  # noqa: BLE001
            msg = str(exc)
            if "click action done" in msg:  # clicked; only the page it leads to is slow
                with contextlib.suppress(Exception):
                    page.wait_for_url(lambda u: u != before, timeout=4500, wait_until="commit")
                return
            if "performing click" in msg:
                raise  # it may have been clicked: never twice
            if "intercepts pointer events" in msg:
                if loc.evaluate(VEIL_JS):
                    loc.click(timeout=1500)
                    return
                over = loc.evaluate(OVER_JS)
                if over == NAMELESS and most_ms < LOADS_MS:
                    Tab._click(loc, go, LOADS_MS)
                    return
                if over:
                    raise PageError(_covered(over)) from None
            to = loc.evaluate("e => (e.closest('a[href]') || {}).href || ''")  # also of one for a new tab
            within = to.partition("#")[0] == before.partition("#")[0] and "#" in to
            if within and not loc.is_visible():
                raise PageError("this link is hidden and only jumps within the page") from None
            if go and not within and to.startswith("http"):
                go(to)  # out of reach (a closed menu, a bar over it), but it says where it leads
                return
            if "intercepts pointer events" in msg and loc.evaluate(KEYED_JS):
                loc.press("Enter", timeout=1500)  # the page's own layout lies over its button: the keyboard still reaches it
                return
            loc.click(timeout=2500)

    def _at(self, idx: Any) -> str:
        return f'[data-compass-i="{idx}"]'

    def first_named(self, spec: dict, idx: Any) -> bool:
        return bool(self.on(lambda tab: self._in(tab, self._at(idx)).evaluate(FIRST_NAMED_JS, [spec, str(idx)])))

    def live_spec(self, idx: Any) -> dict | None:
        return self.on(lambda tab: self._in(tab, self._at(idx)).evaluate(SPEC_JS, str(idx)))

    def link_href(self, idx: Any) -> str:
        """Return the full browser-resolved ``href`` for an observed link element (honors ``<base>``, frames, long URLs)."""
        def work(tab):
            sel = self._at(idx)
            fr = self._in(tab, sel)
            return str(fr.evaluate(
                "i => { const e = document.querySelector('[data-compass-i=\"' + i + '\"]');"
                " if (!e) return '';"
                " const a = e.tagName === 'A' ? e : e.closest('a[href]');"
                " return a && a.getAttribute('href') ? (a.href || '') : ''; }",
                str(idx),
            ) or "")
        return self.on(work)

    def answer_el(self, answer: str, asked: list[str] | None = None) -> dict | None:
        """``asked``: the task's words, to know the fact it asks for from the same words elsewhere on the page."""
        try:
            return self.on(lambda tab: tab.evaluate(ANSWER_EL_JS, [answer, asked or []]))
        except Exception:  # noqa: BLE001
            return None

    def by_columns(self, answer: str, line: str) -> list[tuple[str, str]]:
        """The table row ``line`` as (column, cell), the cell that says ``answer`` first. [] when it is in none, or in several."""
        try:
            return [(str(head), str(cell)) for head, cell in self.on(lambda tab: tab.evaluate(UNDER_JS, [answer, line]))]
        except Exception as exc:  # noqa: BLE001
            if "crashed" in str(exc):
                raise
            return []

    def ranks(self, answer: str, line: str) -> list[str]:
        """Where the table row that says ``answer`` comes in each column of numbers or days: "Latitude = 1.05, the highest of 18 rows here"."""
        try:
            return [x for head, cell, column in self.on(lambda tab: tab.evaluate(COLUMNS_JS, [answer, line])) if head and (x := rank_of(head, cell, column))][:4]
        except Exception as exc:  # noqa: BLE001
            if "crashed" in str(exc):
                raise
            return []

    def _misread(self, answer: str, line: str, said: str) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
        """The row by its columns, and those cells of it that ``said`` names, when it does not name the column the answer stands under."""
        row = self.by_columns(answer, line)
        its = re.findall(r"[^\W_]+", _low(_URL_IN_TEXT.sub(" ", said)))
        words = lambda head: re.findall(r"[^\W_]+", _low(head))  # noqa: E731
        near = lambda w: any(w == x or min(len(w), len(x)) > 2 and (x.startswith(w) or w.startswith(x)) for x in its)  # noqa: E731
        if len(row) < 2 or not words(row[0][0]) or any(near(w) for w in words(row[0][0])):
            return row, []
        return row, [(head, cell) for head, cell in row[1:] if cell and words(head) and all(w in its for w in words(head)) and _low(cell) not in _low(said)]

    def other_column(self, answer: str, line: str, task: str) -> str:
        """What is wrong when the answer stands under a column that the task does not name, and beside it is one that it does name:
        28.3% under "Part.", where the task asks for "Str."."""
        row, named = self._misread(answer, line, task)
        its = ", ".join(f"{head} = {cell}" for head, cell in row[:12] if head)
        return f"{answer!r} stands under {row[0][0]!r}, and the task names {' and '.join(repr(h) for h, _ in named[:4])}; by its columns the row says {its}" if named else ""

    def noted_under(self, name: str, fact: str, line: str) -> str:
        """The same of a number that was noted ("Rome Elo = 2233", and 2233 is its "Str."). A remark only: "year of the best Elo" is right so."""
        row, named = self._misread(fact, line, name) if re.search(r"\d", fact) else ([], [])
        other = next(((head, cell) for head, cell in named if re.search(r"\d", cell)), None)
        return f"LOOK AGAIN: {fact} stands under {row[0][0]!r}, and {other[0]!r} there is {other[1]}. If it was meant as the {other[0]}, what was picked by it may be wrong: go back and compare the right column" if other else ""

    def heads(self) -> list[tuple[str, str]]:
        """The page's headings: which kind each is ("H1"), and its words."""
        try:
            return self.on(lambda tab: tab.evaluate("() => {" + _PRELUDE + " return every('h1,h2,h3,[role=heading]').filter(vis).map(e => [e.tagName, norm(e.innerText)]).filter(x => x[1]).slice(0, 60); }"))
        except Exception:  # noqa: BLE001
            return []

    def cross(self, answer: str, values: dict[str, str]) -> dict | None:
        """The two values that name the answer's row and its column in a table, when no other table says something else."""
        try:
            got = self.on(lambda tab: tab.evaluate(CROSS_JS, [answer, values])) if len(values) > 1 else None
            return got if got and _low(self.read_cross(values[got["row"]], values[got["col"]])) == _low(answer) else None
        except Exception:  # noqa: BLE001
            return None

    def read_cross(self, row: str, col: str) -> str | None:
        return self.on(lambda tab: tab.evaluate(READ_CROSS_JS, [row, col]))

    def stands(self, sel: str, verb: str, value: str) -> bool:
        """Is what the step would set already so: the tab that is open, the radio button or the option that is chosen?"""
        try:
            if verb == "choose":
                got = self.value_of(sel)
                return bool(got) and "\n" not in got[0] and (same_option(got[0], value) or _low(got[1]) == _low(value))
            return bool(self.on(lambda tab: self._of(self._in(tab, sel).locator(sel).first, """(e, verb) => { const b = e.control || e;
              return b.matches('[role=tab][aria-selected=true],[role=radio][aria-checked=true],[role=menuitemradio][aria-checked=true],input[type=radio]:checked') ||
              verb === 'check' && b.matches('input[type=checkbox]:checked,[role=checkbox][aria-checked=true],[role=switch][aria-checked=true]'); }""", verb)))
        except Exception:  # noqa: BLE001
            return False

    def sections(self) -> list[tuple[str, str]]:
        """What heads the parts of the page, from top to bottom: headings, table captions, a row that is one wide cell."""
        try:
            return self.on(lambda tab: tab.evaluate("() => {" + _PRELUDE + """ return every('h1,h2,h3,h4,h5,h6,caption,legend,summary,[role=heading],tr > :only-child').filter(vis)
              .filter(e => !e.matches('td,th') || e.colSpan > 1).map(e => [e.matches('td,th') ? 'ROW' : e.matches('[role=heading]') ? 'H' + (e.getAttribute('aria-level') || 2) : e.tagName, norm(e.innerText)])
              .filter(x => x[1] && x[1].length <= 80).slice(0, 400); }"""))
        except Exception:  # noqa: BLE001
            return []

    def under_another(self, said: str, col: str) -> bool:
        """Is this in a column of another name: the table of this page has them in another order?"""
        try:
            return bool(self.on(lambda tab: tab.evaluate(ELSEWHERE_JS, [said, col])))
        except Exception:  # noqa: BLE001
            return False

    def on_other_card(self, parts: list[str], things: list[str]) -> bool:
        """Does this page about one of ``things`` say this only on the cards of other ones?"""
        try:
            return bool(self.on(lambda tab: tab.evaluate(OTHER_CARD_JS, [parts, things])))
        except Exception:  # noqa: BLE001
            return False

    def rested(self, said: str) -> bool:
        """Is this no number that a script wrote just now? If it is, wait until it would have rested: then it must be read again."""
        try:
            ago = self.on(lambda tab: tab.evaluate(WRITTEN_JS, said)) if re.search(r"\d", said) else None
        except Exception:  # noqa: BLE001
            return True
        if ago is None or ago >= REST_MS:
            return True
        self.on(lambda tab: tab.wait_for_timeout(REST_MS - ago))
        return False

    def struck(self, said: str) -> bool:
        """Does the page show this only crossed out?"""
        try:
            return bool(self.on(lambda tab: tab.evaluate(STRUCK_JS, said)))
        except Exception:  # noqa: BLE001
            return False

    def read_el(self, el: dict, says: bool = False) -> str | None:
        got = self._read_el(el if says else {k: v for k, v in el.items() if k != "says"})
        return got.strip(" " + _QUOTES) if got and el.get("quoted") else got

    def _read_el(self, el: dict) -> str | None:
        try:
            return self.on(lambda tab: tab.evaluate(READ_EL_JS, el))
        except Exception:  # noqa: BLE001
            return None

    def learn_list(self, rows: list[list[str]]) -> dict | None:
        """The repeating block on the page that ``rows`` were read from, and the way to each value in it."""
        try:
            return self.on(lambda tab: tab.evaluate("(rows) => {" + _PRELUDE + several.LEARN_LIST_JS + "}", rows))
        except Exception:  # noqa: BLE001
            return None

    def uncut(self, values: list[str]) -> dict[str, str]:
        """The whole of each text that the page cuts short with dots, where a tooltip has it."""
        cut = [v for v in dict.fromkeys(values) if re.search(r"(?:\.{3}|\u2026)$", v)]
        try:
            return self.on(lambda tab: tab.evaluate("(cut) => {" + _PRELUDE + several.UNCUT_JS + "}", cut)) if cut else {}
        except Exception:  # noqa: BLE001
            return {}

    def recut(self, values: list[str]) -> dict[str, str]:
        """How the page shows each of these texts, where it cuts them short and only a tooltip has the whole."""
        try:
            return self.on(lambda tab: tab.evaluate("(full) => {" + _PRELUDE + several.RECUT_JS + "}", values))
        except Exception:  # noqa: BLE001
            return {}

    def read_list(self, spec: dict) -> dict | None:
        try:
            return self.on(lambda tab: tab.evaluate("(spec) => {" + _PRELUDE + several.READ_LIST_JS + "}", spec))
        except Exception:  # noqa: BLE001
            return None

    def next_part(self, spec: dict, name: str, page: int = 2) -> dict | None:
        """The control that shows the next part of the list, by its name or, with none, by what such controls are called."""
        return self.on(lambda tab: tab.evaluate("([spec, name, page]) => {" + _PRELUDE + several.NEXT_JS + "}", [spec, name, page]))

    def read_on(self, spec: dict, most_s: float) -> tuple[list[list[str]], str]:
        """Every row of a list that goes on after the page or below it, or what kept it from being read to its end.

        ``spec``: the list, with ``more`` (the control that leads on, or "here"), ``want`` (how many things, 0 for all), ``only``
        (never leave this page) and, once learned, ``size`` (the rows on a full page). A list with a gap is worse than none:
        when it is not certain that the next part came, or that there is none, nothing is returned."""
        end = time.monotonic() + most_s
        first = {k: v for k, v in spec.items() if k != "rows"}
        want, name = spec["want"], "" if _low(spec["more"]) == "here" else spec["more"]

        def now(was: list | None = None, at: str = "") -> list | None:
            """The rows the page shows once they differ from ``was`` and have come to rest; ``was`` if another address than ``at`` has the same."""
            t0 = time.monotonic()
            stop, last, since = min(end, t0 + 12.0), None, 0.0
            while time.monotonic() < stop:
                rows = (self.read_list(first) or {}).get("rows")
                if rows and rows == was and time.monotonic() - t0 > 2.0 and not self.loading() and self.url() != at:
                    return rows
                if not rows or rows == was:
                    last = None
                elif rows != last:
                    last, since = rows, time.monotonic()
                elif time.monotonic() - since > 0.3 and not self.loading() or time.monotonic() - since > 2.0:
                    return rows
                self.on(lambda t: t.wait_for_timeout(100))
            return None

        def leads_on() -> dict | None:
            to = self.next_part(first, name, page + 1)
            if to is None:  # the page may still be drawing it
                self.on(lambda t: t.wait_for_timeout(600))
                to = self.next_part(first, name, page + 1)
            return to if to and not to.get("dead") else None

        shown = now()
        if not shown:
            return [], "the list was not found on the page, or not every thing in it shows the same facts"
        rows, page, size, same = list(shown), 1, len(shown), False
        while not (want and len(rows) >= want or spec.get("only")):
            if len(rows) > several.MOST_READ or page > several.MOST_PAGES or time.monotonic() > end:
                return [], f"the list goes on after {len(rows)} rows on {page} pages"
            to = leads_on()
            if to is None:
                if name and page == 1 and size >= spec.get("size", 0):
                    return [], f"there is no control {name!r} by the list"
                grown = self._grown(first, shown) if not name else None
                if not grown:
                    break
                shown, rows, page = grown, list(grown), page + 1
                continue
            name, first["under"] = name or to["name"], to["under"]
            self.strayed, at = True, self.url()
            self.act("click", to["sel"])
            got = now(shown, at)
            if not got or got == shown and same:
                return [], f"part {page + 1} of the list did not come"
            if got == shown:  # "Next" on a list's bare address may lead to its page 1: once more from there
                same = True
                continue
            if got[:len(shown)] == shown:  # added below
                rows = list(got)
            elif got[:2] == shown[-2:] or got == rows[:len(got)]:
                return [], "the parts of the list overlap"
            else:
                rows += got
            shown, page = got, page + 1
        self.strayed = False
        spec.update(size=size, more=name or "here", under=first.get("under", False))
        return rows[:want] if want else rows, ""

    def _grown(self, spec: dict, shown: list) -> list | None:
        """The rows after a scroll to the end of the page, if that brought more."""
        self.on(lambda t: t.evaluate("() => window.scrollTo(0, document.documentElement.scrollHeight)"))
        end, busy = time.monotonic() + 8.0, time.monotonic() + 0.8
        while time.monotonic() < end and (time.monotonic() < busy or self.loading()):
            rows = (self.read_list(spec) or {}).get("rows") or []
            if len(rows) > len(shown) and rows[:len(shown)] == shown:
                return rows
            self.on(lambda t: t.wait_for_timeout(100))
        return None

    def read_label(self, label: str, block: bool = False) -> str | None:
        try:
            return self.on(lambda tab: tab.evaluate(READ_LABEL_JS, [label, block]))
        except Exception:  # noqa: BLE001
            return None

    TITLE_JS = "() => { const of = (tag) => [...document.querySelectorAll(tag)].map(e => e.innerText.trim()).filter(Boolean); return [document.title, ...(of('h1').length ? of('h1').slice(0, 4) : of('h2').slice(0, 1))]; }"
    HEAD_JS = "() => [document.title, ...[...document.querySelectorAll('h1,h2')].slice(0, 6).map(e => e.innerText)]"

    def head(self) -> str:
        """The page's title and its main heading. Those below it also name others ("compare with ...")."""
        try:
            return "\n".join(self.on(lambda tab: tab.evaluate(self.TITLE_JS)))
        except Exception:  # noqa: BLE001
            return ""

    def is_headed(self, values: list[str]) -> bool:
        """Does the page's title or its main heading say what the task names?"""
        head, path = self.head(), unquote(urlsplit(self.url()).path)
        # "trim_mean" over the page /generated/scipy.stats.trim_mean.html says all of scipy.stats.trim_mean
        in_full = lambda v: bool(end := _PARTS["end"](v)) and value_in(head, {"v": end}) and re.search(rf"/{re.escape(v)}(?:\.html?)?/?$", path, re.I)  # noqa: E731
        return any(value_in(head, {"v": v}) or in_full(v) for v in [v for v in values if re.search(r"[^\W\d_]{3}", v)] or values)

    def is_about(self, values: list[str]) -> bool:
        """Is the page about what the task names: does its title, heading or address say so, and its text all the names? What
        stands in a box was only typed there."""
        url, text = self.state()
        named = [v for v in values if re.search(r"[^\W\d_]{3}", v)] or values
        head = "\n".join([url, *self.on(lambda tab: tab.evaluate(self.HEAD_JS))])
        shown = head + "\n" + "\n".join(x for x in text.split("\n") if not x.startswith('Box "'))
        return bool(named) and all(value_in(shown, {"v": v}) for v in named) and any(value_in(head, {"v": v}) for v in named)

    def read_fact(self, name: str) -> str | None:
        """What the page says beside or after this very name ("Family" for "family"), if it says one thing only."""
        got = [self.read_label(name), self.read_label(name, True), self.on(lambda tab: tab.evaluate(UNDER_HEAD_JS, name))]
        got += [m[1] for x in self.state()[1].split("\n") if (m := re.fullmatch(re.escape(_low(name)) + r"\s*:\s*(\S.*)", squash(x), re.I))]
        got = [re.sub(r"(?:\s*\[\w{1,3}\])+$", "", v) for v in got if v]  # footnotes
        got = {_low(v): v for v in got if v}
        return next(iter(got.values())) if len(got) == 1 and len(next(iter(got))) <= 120 else None

    def beside(self, answer: str, value: str, asked: list[str] | None = None) -> dict | None:
        """The way from a name the task gives to the answer in its card or row, if there is one. ``asked``: as in ``answer_el``."""
        try:
            return self.on(lambda tab: tab.evaluate(BESIDE_JS, [answer, value, asked or []]))
        except Exception:  # noqa: BLE001
            return None

    def whose(self, el: dict | None, values: dict[str, str]) -> dict[str, int] | None:
        """For each value of the task that the row or card of the answer says: how far up from the answer that is. None: not known."""
        try:
            return self.on(lambda tab: tab.evaluate(WHOSE_JS, [el, values])) if el and el.get("sel") else None
        except Exception:  # noqa: BLE001
            return None

    def is_its(self, el: dict | None, said: str, values: dict[str, str], ups: dict[str, int], row: bool = False) -> bool:
        """Does the row or card in which ``said`` stands now say this task's values? In doubt it does not. ``row``: it was read
        beside such a value, so the same words in other rows ("Yes") don't matter."""
        try:
            return bool(self.on(lambda tab: tab.evaluate(IS_ITS_JS, [el, said, values, ups, row, [*self.codes.values()]])))
        except Exception:  # noqa: BLE001
            return False

    def read_beside(self, value: str, way: dict, says: bool = False) -> str | None:
        try:
            return self.on(lambda tab: tab.evaluate(READ_BESIDE_JS, [value, way if says else {k: v for k, v in way.items() if k != "says"}]))
        except Exception:  # noqa: BLE001
            return None

    def in_its_row(self, el: dict | None, value: str, way: dict | None) -> bool:
        """Does the row that is read now still say the words of the task that the learned one said ("National Day")? It takes an
        answer away and never gives another one."""
        got = [(self.read_el(el), lambda: self.read_el(el, True))] if el and el.get("says") else []
        got += [(self.read_beside(value, way), lambda: self.read_beside(value, way, True))] if way and way.get("says") else []
        return not any(plain for plain, _ in got) or any(plain and plain == strict() for plain, strict in got)

    def block_lines(self, idx: Any) -> list[str]:
        return self.on(lambda tab: self._in(tab, self._at(idx)).evaluate(BLOCK_JS, str(idx)))

    def text_el(self, text: str, near: str, idx: int) -> dict:
        """Number the one element that says exactly ``text`` (in the block that says ``near``)."""
        return self.on(lambda tab: tab.evaluate(TEXT_EL_JS, [text, near, idx]))

    def way_out(self, sel: str, idx: int) -> dict | None:
        """The button that closes the cookie notice lying over the element at ``sel``, if that is what lies there."""
        try:
            return self.on(lambda tab: tab.locator(sel).first.evaluate(WAY_OUT_JS, idx, timeout=1000))
        except Exception:  # noqa: BLE001 - it is gone, or in a frame: the model looks at it
            return None

    def value_source(self, value: str) -> dict | None:
        """Where the page shows ``value`` (a demo password printed next to the form), as a way to read it again.

        The result names the place, never the value: a pattern around it in its line, or the element holding it.
        """
        if not value:
            return None
        _, text = self.state()
        spec = _answer_spec(value, value, text, {})
        if spec.get("kind") == "pattern" and _low(value) not in (_low(spec["pre"]) + _low(spec["post"])):
            return {"kind": "pattern", "pre": spec["pre"], "post": spec["post"]}
        el = self.answer_el(value)
        return {"el": el} if el else None

    def read_source(self, src: dict) -> str | None:
        if src.get("el"):
            return self.read_el(src["el"])
        _, text = self.state()
        got, _ = read_answer({"kind": "pattern", "pre": src.get("pre", ""), "post": src.get("post", "")}, text, {})
        return got

    def still_there(self, idx: Any) -> bool:
        """Is this the page that the last step was done on, with that element still on it?"""
        try:
            return isinstance(idx, int) and idx >= 0 and bool(self.on(lambda tab: tab.evaluate(
                "n => !!window.__compassSeen && !!document.querySelector('[data-compass-i=\"' + n + '\"]')", idx)))
        except Exception:  # noqa: BLE001 - it is just being replaced
            return False

    def in_calendar(self, sel: str) -> dict:
        """What a click there means, if it is in a calendar: a day, or the turning of a page."""
        from compass.calendars import AT_JS
        return self.on(lambda tab: self._of(self._in(tab, sel).locator(sel).first, AT_JS)) or {}

    def value_of(self, sel: str) -> list[str] | None:
        return self.on(lambda tab: self._in(tab, sel).evaluate(VALUE_JS, sel))

    def wait_until(self, pred: Callable[[str, str], bool], most_s: float, quiet_s: float = 0.0, still: Callable[[str, str], None] | None = None) -> bool:
        """Poll until ``pred`` holds. With ``quiet_s``, give up early once the page has not changed for that long.
        ``still``: told of the page when it has not changed for a moment, while the waiting goes on."""
        end = time.monotonic() + most_s
        last, since, told = None, time.monotonic(), None
        busy = getattr(self.session, "_busy", None)
        while True:
            if self._pending and self._adopt():  # a tab that opened a little late
                self.settle()
                busy = getattr(self.session, "_busy", None)
            try:
                url, text = self.state()
            except Exception:  # noqa: BLE001 - mid-navigation
                url, text = "", ""
            if url and pred(url, text):
                return True
            now = time.monotonic()
            if (url, len(text)) != last:
                last, since = (url, len(text)), now
            elif still and url and told != last and now - since >= STILL_S and not (busy is not None and (busy.loading() or busy.leaving())):
                told = last
                still(url, text)
            elif quiet_s and url and not (busy is not None and (busy.loading() or busy.leaving())) and now - since >= quiet_s:
                return False
            if now > end and not (busy is not None and busy.leaving()):
                return False
            self.on(lambda tab: tab.wait_for_timeout(100))

    def status(self) -> int:
        return getattr(self.session, "_status", 200)

    def refused(self) -> str:
        """Why the page now open is not the site's own (``turned_away``), for a run that has not looked at it."""
        try:
            return turned_away(self.observe(), self.status())
        except Exception:  # noqa: BLE001 - a page that cannot be looked at says nothing
            return ""

    def locked(self) -> bool:
        """The browser's own sign-in box stands before this page."""
        return getattr(self.session, "locked", False)

    def close(self) -> None:
        if not self.session._web._approved:
            self.session._web._sends_nothing = True  # nor what a page posts when it is left
        try:
            self.session.close()
        except Exception:  # noqa: BLE001
            pass
        if getattr(self, "_owns_web", False):
            with contextlib.suppress(Exception):
                self.web.close()
        if self._download_dir is not None and self._owns_download_dir:
            shutil.rmtree(self._download_dir, ignore_errors=True)
            self._download_dir = None


_TELLS = re.compile(r"\b(?:error|warning|invalid|not available)\b|[$\u00a3\u20ac] ?\d", re.I)  # a long line that has to be seen all the same


def read_on(text: str, most: int, reading: tuple) -> int:
    """Where a reader stands in a long text who scrolled ``reading``: ("", 2) twice down, ("quarter-finals", 2) to the second place
    that says so, or ("quarter-finals", 2, 1) once down from there. 0: still at the top. A page drawn as one block of plain text, or a file, has nothing on the screen to go by."""
    (to, n), on = reading[:2], sum(reading[2:])
    if n < 1 or len(text) <= most:
        return 0
    if not to:
        return min(most + (n - 1) * READ_ON_CHARS, max(most, len(text) - READ_ON_CHARS))
    low, at = text.lower(), -1
    for _ in range(n):
        if (nxt := low.find(to.lower(), at + 1)) < 0:
            break
        at = nxt
    if at < most:  # it stands in what is shown anyway
        at, on = most, on - 1
    return 0 if on < 0 and at == most else max(0, min(at + on * READ_ON_CHARS, max(at, len(text) - READ_ON_CHARS)))


def excerpt(text: str, words: list[str], most: int, screen: list[str] | None = None, more: int = MORE_CHARS, reading: tuple = ("", 0)) -> str:
    """The first ``most`` characters, then from further down the whole lines that speak of the task (the rarer the word,
    the sooner) with the lines around them, and what a scroll brought on the screen. On some pages thousands of
    characters of menu come first."""
    if len(text) <= most:
        return text
    lines = text[most:].split("\n")[1:]
    if len(lines) < 2:  # all in one line
        lines = re.findall(r".{1,400}(?:\s|$)", text[most:])
    low = [_low(x) for x in lines]
    keep: dict[int, str] = {}

    def add(i: int, room: int) -> int:
        if 0 <= i < len(lines) and i not in keep and low[i]:
            keep[i] = squash(lines[i])[:600]
            return room - len(keep[i])
        return room
    said: dict[str, list[int]] = {}
    for i, x in enumerate(low):
        for tok in set(re.findall(r"[^\W_]{4,}", x)):
            for w in words:
                if tok.startswith(w) or w.startswith(tok) and len(w) - len(tok) <= len(tok) - 3:  # "award" of "awards", but no "name" of "namespace"
                    said.setdefault(w, []).append(i)
    worth: dict[int, float] = {}
    for hits in said.values():
        for i in set(hits):
            worth[i] = worth.get(i, 0.0) + 1 / len(set(hits))
    brief = more < MORE_CHARS
    if brief:  # an essay about loans says every word of the task: a short line that says one is worth more
        worth = {i: v / max(1.0, len(low[i]) / 150) for i, v in worth.items()}
    room = more
    seen = [_low(x) for x in screen or [] if len(x) >= 8]
    at = [i for x in seen for i in [n for n, y in enumerate(low) if x in y] if sum(x in y for y in low) == 1] if seen else []
    start = read_on(text, most, reading)
    if start:
        rest = text[most:].partition("\n")[2]
        part, seen_to = READ_ON_CHARS, len(text) - len(rest) if "\n" in rest else most  # the line that was cut is not among them
        for i, x in enumerate(lines):
            if seen_to >= start - 200 and part > 0:
                part = add(i, part)
            seen_to += len(x) + 1
    elif at:  # from the first to the last line known to be on the screen
        part, best = more // 2, max(range(min(at), max(at) + 1), key=lambda n: worth.get(n, 0.0))
        size = [min(600, len(x)) for x in low]
        first = min(at)
        while sum(size[first:best + 1]) > part // 2 and first < best:  # a screen of long lines: the one that speaks of the task, and what is around it
            first += 1
        for i in range(first, max(at) + 1):
            if part <= 0:
                break
            part = add(i, part)
        room -= more // 2 - part
    for i in sorted(worth, key=lambda n: (-worth[n], n)):
        if brief and keep and len(low[i]) > 300 and not _TELLS.search(lines[i]):
            continue
        for k in (i, i + 1, i - 1, i + 2):
            if room > 0 and not (brief and k != i and 0 <= k < len(low) and len(low[k]) > 300):
                room = add(k, room)
    out, last = [text[:most]], -1
    for i in sorted(keep):
        if i != last + 1 or last < 0:
            out.append("…(further down)")
        out.append(keep[i])
        last = i
    return "\n".join(out)


def _plain(s: Any) -> str:
    return re.sub(r"[\W_]+", "", unquote(str(s or ""))).casefold()


_WEEKDAY = re.compile(r"\b(?:mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?\b\.?|\b(?:lundi|mardi|mercredi|jeudi|vendredi|samedi|dimanche|montag|dienstag|mittwoch|donnerstag|freitag|"
                      r"samstag|sonntag|lunes|martes|mi[e\u00e9]rcoles|jueves|viernes|s[a\u00e1]bado|domingo|luned[i\u00ec]|marted[i\u00ec]|mercoled[i\u00ec]|gioved[i\u00ec]|venerd[i\u00ec]|sabato|domenica|"
                      r"maandag|dinsdag|woensdag|donderdag|vrijdag|zaterdag|zondag)\b", re.I)


def _next_day(a: dict, b: dict) -> bool:
    """Is ``b`` the control after ``a`` in a row that only counts on: "Mon 4 May", "Tue 5 May"?"""
    plain = lambda e: {k: v for k, v in e.items() if k in ("role", "type", "checked", "disabled", "in_dialog", "frame", "expanded")}  # noqa: E731
    if b["i"] != a["i"] + 1 or plain(a) != plain(b) or any(e.get(k) for e in (a, b) for k in ("href", "options", "calendar", "invalid", "list", "parts")) or (a.get("value") or "") != (b.get("value") or ""):
        return False
    x, y = (re.findall(r"\d+|\D+", _WEEKDAY.sub("", str(e.get("name") or ""))) for e in (a, b))
    apart = [(p, q) for p, q in zip(x, y) if p != q]
    return len(x) == len(y) and len(apart) == 1 and apart[0][0].isdigit() and apart[0][1].isdigit() and int(apart[0][1]) == int(apart[0][0]) + 1


def _rows_of_days(els: list[dict]) -> dict[int, int]:
    """Where a row of at least 7 such controls starts in ``els``, and how many it has: one line says all of them."""
    rows, at = {}, 0
    while at < len(els):
        end = at
        while end + 1 < len(els) and _next_day(els[end], els[end + 1]):
            end += 1
        if end - at >= 6:
            rows[at] = end - at + 1
        at = end + 1
    return rows


def render_observation(obs: dict[str, Any], *, max_text: int = TEXT_CHARS, max_total: int = MAX_OBSERVATION_CHARS, more: int = MORE_CHARS) -> str:
    """The page as the model sees it. What it says twice is said once: a link that is the only one of its name needs no
    neighbour to tell it apart (unless that one speaks of the task), nor an address that only spells its name again.
    Enforces a hard ``max_total`` character budget so pathological pages cannot blow up prompt tokens."""
    says = lambda x: json.dumps(x, ensure_ascii=False)  # noqa: E731
    els, words = obs.get("els") or [], [w for w in obs.get("words") or [] if len(w) > 2]
    alike = Counter((e["role"], _low(e.get("name"))) for e in els)
    here = re.match(r"https?://[^/?#]+", str(obs.get("url", "")))
    head = [f"URL: {untracked(str(obs.get('url', '')))[:1500]}", f"TITLE: {str(obs.get('title', ''))[:300]}"]
    if obs.get("tabs"):
        head.append("TABS (switch_tab value = number): " + "; ".join(
            f"[{t['i']}]{' (current)' if t['current'] else ''} {t['url']}" for t in obs["tabs"]))
    if obs.get("downloads"):
        head.append("DOWNLOADS: " + "; ".join(
            f'{d["filename"]} ({d["size_bytes"]}B)' for d in obs["downloads"]))
    if obs.get("alerts"):
        head.append("ALERTS: " + " | ".join(str(a)[:160] for a in obs["alerts"][:5]))
    if obs.get("visuals"):
        head.append(
            "VISUAL REGIONS (see shows you one: its value is the rect; use click_at value=\"x,y\" ONLY when no numbered DOM control covers it): "
            + "; ".join(
                f"{v['tag']} {says(v.get('label') or v['tag'])} rect=({v['x']},{v['y']},{v['width']}x{v['height']})"
                for v in obs["visuals"][:4]
            )
        )
    text = obs.get("text") or ""
    text_body = excerpt(text, obs.get("words") or [], max_text, obs.get("screen") or [], more, obs.get("reading") or ("", 0)) + (
        "\n…(more text below)" if len(text) > max_text or obs.get("full", 0) > len(text) else "")
    head_len = sum(len(x) + 1 for x in head) + 40
    min_text_room = min(len(text_body), max(1000, max_total // 2))
    el_budget = max(2000, max_total - head_len - min_text_room)
    el_lines: list[str] = ["ELEMENTS (use the number in `el`):"]
    used_el, speaks = len(el_lines[0]) + 1, [True]
    says_so = lambda w, e: w in _low(f"{e.get('name') or ''} {e.get('near') or ''}")  # noqa: E731
    rare = [w for w in words if sum(says_so(w, e) for e in els) <= 20]  # "web" of "the Web file for Pinewick" may be in every row
    omitted = 0
    if any(e.get("in_dialog") for e in els):
        els = [e for e in els if e.get("in_dialog")] + [e for e in els if not e.get("in_dialog")]
    days, told = _rows_of_days(els), 0
    for idx_pos, e in enumerate(els):
        if idx_pos < told:
            continue
        name, near, href = e.get("name") or "", e.get("near") or "", e.get("href") or ""
        if here and not e.get("frame") and re.match(re.escape(here.group(0)) + r"(?=[/?#])", href):
            href = href[here.end():]
        if e["role"] == "link" and len(re.findall(r"[^\W\d_]", name)) > 2 and alike[(e["role"], _low(name))] == 1:
            if not any(w in _low(near) for w in words):
                near = ""
            if _plain(name) == _plain(href.rstrip("/").rpartition("/")[2]):
                href = ""
        bits = [f"[{e['i']}] {e['role']}", says(name)]
        if row := days.get(idx_pos):
            told, last = idx_pos + row, els[idx_pos + row - 1]
            some = els[idx_pos + row // 2]
            bits = [f"[{e['i']}]-[{last['i']}] {e['role']}s", f"{says(name)}, one by one up to {says(last.get('name') or '')} (so [{some['i']}] is {says(some.get('name') or '')})"]
            near = ""
        if e.get("type") and e["type"] not in ("text", "submit", "button"):
            bits.append(f"type={e['type']}")
        if e.get("calendar"):
            bits.append("(opens a calendar: fill it with the date, or for a stay with both: \"5 May 2027 to 9 May 2027\")")
        if e.get("parts"):
            bits.append(f"(one box for the whole {e['parts']}: fill it with all of it)")
        if e.get("list"):
            bits.append("(opens a list: choose from it)")
        if e["role"] == "note":
            bits.append("(says more, not in PAGE TEXT yet: hover it to read that)")
        if near and _low(near) != _low(name):
            bits.append(f"near {says(near)}")
        if "value" in e and e["value"] != "":
            bits.append(f"value={says(e['value'])}")
        if "checked" in e:
            bits.append("checked" if e["checked"] else "unchecked")
        if e.get("options"):
            bits.append("options=" + says(e["options"][:12]) + (f" ({e['many']} in all)" if e.get("many", 0) > len(e["options"][:12]) else ""))
        if href:
            bits.append(f"href={href}")
        if e.get("disabled"):
            bits.append("disabled")
        if e.get("expanded"):
            bits.append("expanded")
        if e.get("invalid"):
            bits.append(f"invalid={says(e['invalid'])}")
        if e.get("in_dialog"):
            bits.append("in dialog")
        if e.get("frame"):
            bits.append(f"in frame {says(e['frame'])}")
        line = " ".join(bits)[:2000]
        el_lines.append(line)
        used_el += len(line) + 1
        speaks.append(e["role"] != "link" or bool(e.get("in_dialog")) or any(says_so(w, e) for w in rare))
    for spare in (True, False):  # too many: the last links go, and of controls and what speaks of the task only what then is still too much
        for n in range(len(el_lines) - 1, 1, -1):
            if used_el > el_budget and not (spare and speaks[n]):
                used_el -= len(el_lines.pop(n)) + 1
                speaks.pop(n)
                omitted += 1
    if omitted:
        el_lines.append(f"…({omitted} more element(s) omitted for prompt budget)")
    out = [*head, *el_lines, "PAGE TEXT:"]
    remaining = max(500, max_total - sum(len(x) + 1 for x in out))
    if len(text_body) > remaining:
        suffix = "\n…(truncated for prompt budget)"
        text_body = text_body[:max(0, remaining - len(suffix))] + suffix
    out.append(text_body)
    return "\n".join(out).encode("utf-8", "replace").decode("utf-8")  # a name cut in the middle of an emoji


# ---- recording and checking one step ---------------------------------------------------------------------------------

def _after_marks(before_text: str, after_text: str) -> list[str]:
    """Up to three short lines the step made appear: the evidence that it did something."""
    old = {_low(x) for x in _lines(before_text)}
    fresh = [x for x in _lines(after_text) if _low(x) not in old and 2 < len(x) <= 80 and not x.startswith("File ")]  # a file changes
    fresh.sort(key=_mark_rank)
    return fresh[:3]


def _gone_marks(before_text: str, after_text: str) -> list[str]:
    now = {_low(x) for x in _lines(after_text)}
    gone = [x for x in _lines(before_text) if _low(x) not in now and 2 < len(x) <= 80]
    gone.sort(key=_mark_rank)
    return gone[:3]


def _mark_rank(line: str) -> tuple:
    """Lines without numbers vary less; a message ("Your password is invalid!") says more than one word ("Selenium")."""
    return (bool(re.search(r"\d", line)), len(line) < 12, abs(len(line) - 35))


def observed_change(before_url: str, before_text: str, after_url: str, after_text: str) -> dict[str, Any]:
    """What a step visibly did: a new address, else lines that appeared, else lines that went."""
    if _path_key(after_url) != _path_key(before_url):
        return {"url": _path_key(after_url)}
    appear = _after_marks(before_text, after_text)
    if appear:
        return {"appear": appear}
    gone = _gone_marks(before_text, after_text)
    return {"gone": gone} if gone else {}


def chosen_by_task(step: dict) -> bool:
    """Did a value from the task pick the element: by its name, or by the card it stands in?"""
    t = step.get("target") or {}
    return bool(step.get("picked") or step.get("leads")) or any("{" in str(t.get(k) or "") for k in ("name", "near", "within"))


def _mark_shown(mark: str, line: str) -> bool:
    """Does ``line`` show a recorded mark? ``{*}`` in it stands for whatever the answer is this time."""
    pre, gap, post = mark.partition("{*}")
    if not gap:
        return _shown(mark, line)
    return bool(re.match("^" + _ctx_rx(pre) + r"\s*\S.*?\s*" + _ctx_rx(post) + "$", squash(line), re.I))


def check_after(step: dict, url: str, text: str, values: dict[str, str], ids_follow: bool = False,
                before_text: str | None = None) -> bool:
    """Did the step do what it did when recorded? With ``before_text``, a line only counts as having appeared if the
    page did not already show it before the step (a product name in the listing proves nothing about the cart)."""
    after = step.get("after") or {}
    if after.get("url"):
        named_by_task = chosen_by_task(step)
        # a link with a fixed name that led to the value's own page: no link followed before it says that page is right
        if step.get("verb") == "click" and not named_by_task and ids_follow and not _says_numbers(after["url"], str(step.get("before") or ""), url, values):
            return False
        if _path_matches(after["url"], url, values, ids_follow=ids_follow or named_by_task):
            return True
        # A search with one hit opens it, and its address holds that thing's number. Another one's is right only if the
        # address says what was searched for in the same place, or the page has a line that says exactly that.
        if step.get("typed") and all("{" + n in after["url"].partition("?")[0] for n in step["typed"]) and _path_matches(after["url"], url, values, ids_follow=True):
            return True
        said = {_low(x) for x in _lines(text)} if step.get("typed") else set()
        return bool(said) and all(_low(values.get(n)) in said for n in step["typed"]) and \
            _path_matches(after["url"], url, values, ids_follow=True)
    appear = [fill_in(x, values) for x in after.get("appear") or []]
    gone = [fill_in(x, values) for x in after.get("gone") or []]
    old = {_low(x) for x in _lines(before_text)} if before_text is not None else set()
    if appear and before_text is not None and "{" in str((step.get("target") or {}).get("name") or "") and not any(
            "{" in x for x in after.get("appear") or []):
        # the task chose the element (the "Dog" button, learned on "Cat"): what it shows may differ, but it must show
        # something new (the answer is then read where the learned one was)
        return any(_low(line) not in old for line in _lines(text))
    if (step.get("target") or {}).get("role") == "option" and chosen_by_task(step) and before_text is not None:
        return {_low(x) for x in _lines(text)} != old  # taking a suggestion closes the list, whatever it said
    if appear:
        new = [x for x in _lines(text) if _low(x) not in old]
        return any(_mark_shown(x, line) for x in appear for line in new) or before_text is not None and any(
            value_in(line, {n: str(values.get(n) or "")}) for n in step.get("entered") or [] if values.get(n) for line in new if not line.startswith('Box "'))
    if after.get("any") and before_text is not None:  # what goes depends on the value typed before: something must change
        return {_low(x) for x in _lines(text)} != old
    if gone:
        lines = {_low(x) for x in _lines(text)}
        return any(_low(x) not in lines and (before_text is None or _low(x) in old) for x in gone)
    return True


def went_to(link: str, recorded: str, before_url: str, url: str, values: dict[str, str] | None = None, name: str = "") -> bool:
    """Did a click on ``link``, the one the task names, open the page it points to? Then the page is right whatever words
    its address is made of ("/mens-tee" for "Men's Tee"). It must be the same kind of address as the recorded one.
    A link may send on to another page of its section (/leave/module to /leave/list), if a value names the section, and from a
    number to the ``name`` that the link has (/compound/2519 to /compound/caffeine)."""
    if not link.startswith("http") or _path_key(url) == _path_key(before_url):
        return False
    to, now = urlsplit(link), urlsplit(url)
    parts = lambda path: len([x for x in path.split("/") if x])  # noqa: E731
    if to.hostname != now.hostname or parts(now.path) != parts(recorded.partition("?")[0]):
        return False
    a, b = _decoded(to.path.rstrip("/")).split("/"), _decoded(now.path.rstrip("/")).split("/")
    if a != b and a[:-1] == b[:-1] and {_slug(v) for v in (values or {}).values()} & set(b[1:-1]):
        return True
    if a[:-1] == b[:-1] and a[-1].isdigit() and name and _slug(name) == b[-1]:
        return True
    if a == b and set(to.query.split("&")) - {""} <= set(now.query.split("&")):
        return True
    # a link that counts the click first and says itself where it leads: "/search/r?entry=/entries/sorites-paradox/&rank=0"
    leads = [urlsplit(v) for _, v in parse_qsl(to.query) if v.startswith(("/", "http"))]
    return len(leads) == 1 and (x := leads[0]).hostname in (None, now.hostname) and not x.query and (
        path := _decoded(x.path.rstrip("/")).split("/")) == b and any(w in path[-1] for w in re.findall(r"[^\W_]{4,}", _low(name)))


def _same_page(recorded: str, landed: tuple[str, str] | None, url: str) -> bool:
    """Is ``url`` still the page a followed link opened, and ``recorded`` the one it opened when the route was saved?"""
    return bool(landed) and recorded.partition("?")[0] == landed[0].partition("?")[0] and \
        _path_key(url).partition("?")[0] == _path_key(landed[1]).partition("?")[0]


def _one_thing(address: str, values: list[str]) -> bool:
    """Does a fixed address look like the page of one particular thing (``/product/5``, ``/tops/mens-slim-tee``)?"""
    path = _low(unquote(_path_key(address)))
    words = {w for v in values for w in re.findall(r"[a-z]{4,}", _low(v))}
    return bool(re.search(r"\d", path)) or any(w in path for w in words)


_GO = re.compile(r"\W*(?:go|search|find|show|view|filter|apply(?: filters?)?|look ?up)(?: (?:results?|all|it|now|list))?\W*$", re.I)  # shows what was chosen


def acting_params(skill: dict) -> set[str]:
    """The parameters that change what the route does: typed, chosen, named as a target, or part of an address.

    A parameter that only shows up in what the page says afterwards does not steer anything, so a route with one
    replays only the task it was learned on (an exact repeat), never one with another value.
    """
    kept_indices = {
        c["kept"]
        for r in (skill.get("answer") or {}).get("cells") or []
        for c in r
        if isinstance(c, dict) and isinstance(c.get("kept"), int)
    }
    used: set[str] = {*(skill.get("about") or []), *(skill.get("shown") or {})}  # the page the answer is read from has to say them
    kept_used: set[str] = set()  # params that already steered a step whose value was kept and used in the final answer
    keep_idx = 0
    rx = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]{0,39})(?::\w+)?\}")
    tied = False
    for st in skill.get("steps") or []:
        if st.get("verb") == "keep":
            if keep_idx in kept_indices:
                kept_used |= used
            keep_idx += 1
            continue
        if st.get("verb") == "goto" and used and st.get("one_thing") and "{" not in str(st.get("value") or ""):
            used = set(skill.get("about") or []) | kept_used  # whatever the values chose since the last used keep, this goes to one fixed page
            tied = not kept_used
            continue
        t, t2 = st.get("target") or {}, st.get("target2") or {}
        for field_ in (st.get("value"), st.get("leads"), t.get("name"), t.get("near"), t.get("within"), *(t.get("cands") or []), st.get("before"),
                       (st.get("after") or {}).get("url"), t2.get("name"), t2.get("near")):
            used.update(rx.findall(str(field_ or "")))
    used.update(rx.findall(str(skill.get("start_url") or "")))
    # a number nobody typed or chose, in the address after values that were: a setting left as it was ("28 days")
    said = " ".join(str(x or "") for st in skill.get("steps") or [] for t in (st.get("target") or {}, st.get("target2") or {}) for x in (
        st.get("value"), st.get("leads"), t.get("name"), t.get("near"), t.get("within"), *(t.get("cands") or []))) + str(skill.get("start_url") or "")
    set_ = any(st.get("verb") in ("fill", "choose") and rx.search(str(st.get("value") or "")) for st in skill.get("steps") or [])
    used -= {n for n in skill.get("numbers") or [] if set_ and n not in rx.findall(said)}
    # nor does anything else nobody typed or chose that only the address says (the day or the room a box already had): another
    # task's would go unsaid, and this one's be sent. That the page's heading has to say it comes too late where something was
    # sent. Where nothing is typed or sent a link only opens a page, and its address has to say this task's value
    steps, told = skill.get("steps") or [], str(skill.get("start_url") or "")
    sent = any(st.get("commits") or st.get("sends") and not st.get("asks") for st in steps)
    looks = not sent and all(st.get("verb") in ("click", "goto", "scroll", "wait", "hover") for st in steps)
    for st in steps:
        to = str((st.get("after") or {}).get("url") or "")
        told += " ".join(str(x) for k, x in st.items() if k not in ("before", "after", "fact"))
        told += to if looks and (st.get("target") or {}).get("role") == "link" and not _DAY_GAP.search(to) else ""
    used &= {*rx.findall(told), *(() if sent else (*(skill.get("about") or []), *(skill.get("shown") or {})))}
    if tied and not used:
        return used  # the page of one thing: another name is not on it
    # A value can also pick the line or the card the answer is read from. That is enough only when nothing was clicked
    # without a value behind it: an unmarked "Add to cart" may have been about this very value.
    ans = skill.get("answer") or {}
    steps = skill.get("steps") or []
    loose = [st for i, st in enumerate(steps) if not (
        st.get("verb") in ("scroll", "wait", "hover", "back", "goto", "keep") or chosen_by_task(st) or DISMISS.search(
            str((st.get("target") or {}).get("name") or "")) or rx.search(str(st.get("value") or ""))
        or rx.search(str((st.get("after") or {}).get("url") or ""))  # the search box's button: /search?q={product}
        or (st.get("verb") == "press" and i and steps[i - 1].get("verb") == "fill" and rx.search(str(steps[i - 1].get("value") or ""))))]
    # A link that only opened a page ("Drivers") did nothing about a value; its row on that page still has to say it. Nor did
    # the "Go" beside a list or a box that a value of the task went into.
    opened = all(st.get("verb") == "click" and (st.get("after") or {}).get("url") and (
        (st.get("target") or {}).get("role") == "link" or not (st.get("sends") or st.get("commits")) and i and _GO.match(
            str((st.get("target") or {}).get("name") or "")) and steps[i - 1].get("verb") in ("fill", "choose") and rx.search(
                str(steps[i - 1].get("value") or ""))) for i, st in enumerate(steps) if st in loose)
    named = [{x["beside"]["param"] for _ in [0] if x.get("beside") and opened} | set((x.get("cross") or {}).values() if opened else ()) | (
        set(rx.findall(x.get("pre") or "") + rx.findall(x.get("post") or "") + rx.findall((x.get("section") or ["", ""])[1])) if not loose and x.get("kind") == "pattern" else set())
        for x in ([c["fact"] for r in ans.get("cells") or [] for c in r if "fact" in c] or [ans])]
    used.update(set.intersection(*named))  # of several facts, each has to be that value's own
    used.update(x for p in ans.get("pick") or [] for x in rx.findall(p["value"]))  # "under {price}": the choice is made by it
    return used


def likeliest(routes: list[dict], task: str, most: int) -> list[dict]:
    """The saved routes whose task shares the most words with this one, for a model to choose from. Alike: the more used first."""
    def words(x: str) -> set[str]:
        return {w[:5] for w in re.findall(r"[^\W\d_]{3,}", re.sub(r"\{[^{}]*\}", " ", _URL_IN_TEXT.sub(" ", _low(x))))}
    mine = words(task)

    def alike(route: dict) -> float:
        return max(len(mine & w) / (len(w) or 1) ** 0.5 for w in (words(x) for x in [route["summary"], *(route.get("aliases") or [])]))
    return sorted(routes, key=alike, reverse=True)[:most]


_PLACE_WORDS = re.compile(r"\b(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|last|next|previous|other|top|bottom|left|"
                          r"right|most|least|cheapest|dearest|highest|lowest|newest|latest|oldest|best|worst|not|without|\d[\d.,]*\w*)\b")


def same_place_asked(skill: dict, task: str, values: dict[str, str]) -> bool:
    """Do both tasks ask for the same one of several things? The words that say which ("second", "cheapest", "without"),
    and numbers, must be the same outside the values. Then the place the answer was read from fits a reworded task too."""
    rest = _low(_URL_IN_TEXT.sub(" ", task))
    for v in sorted((_low(v) for v in values.values()), key=len, reverse=True):
        rest = rest.replace(v, " ") if v else rest
    summary = re.sub(r"\{[^{}]*\}", " ", _low(_URL_IN_TEXT.sub(" ", skill.get("summary") or "")))
    moves = [st for st in skill.get("steps") or [] if (st.get("after") or {}).get("url")]
    if (skill.get("answer") or {}).get("pick"):  # chosen from the whole list by a rule: only the rule must be the same
        rule = lambda x: set(_PLACE_WORDS.findall(x)) | set(re.findall(r"\w{3,}est\b", x))  # noqa: E731
        return rule(rest) == rule(summary) and all(chosen_by_task(st) or "{" not in str(st) for st in moves[-1:])
    return sorted(set(_PLACE_WORDS.findall(rest))) == sorted(set(_PLACE_WORDS.findall(summary))) and \
        bool(moves) and (chosen_by_task(moves[-1]) or "{" in moves[-1]["after"]["url"].replace("{*}", ""))
    # and it is the page of the thing the task names (its link, or /search?q={name}), not a list


def names_in(task: str) -> set[str]:
    """What a task names: its numbers and capitalised words, but for one that only starts a sentence."""
    rest = _URL_IN_TEXT.sub(" ", task)
    starts = {m.group(1) for m in re.finditer(r"(?:^|[.!?:]\s+)([^\W\d_]\w*)", rest)}
    return {_low(w) for w in re.findall(r"[^\W\d_]*\d+(?:[.,]\d+)+[\w'’-]*|\w[\w'’-]*", rest) if re.search(r"\d", w) or (w[0].isupper() and w not in starts and w != "I")}


def says_name(text: str, name: str) -> bool:
    """Does the text say a name of the task? A number only as a whole one: "500" is not in "2,500"."""
    return re.search((r"(?<!\d[.,])" if name[:1].isdigit() else "") + _bounded(name) + (r"(?![.,]\d)" if name[-1:].isdigit() else ""), text, re.I) is not None


def shows_other(skill: dict, values: dict[str, str], text: str) -> bool:
    """Does the page still say what it said of the thing the route was learned with ("Sweden"), or not what the task says now ("Finland")?"""
    says = lambda v: bool(re.search(_bounded(_low(v)), _low(text)))  # noqa: E731
    # "New York" is not York: it has to stand somewhere without another name beside it
    alone = lambda v: any(not re.search(r"[A-Z][\w'\u2019.-]* $", text[:m.start()]) and not re.match(r" [A-Z]", text[m.end():]) for m in re.finditer(rf"(?<![^\W_]){re.escape(squash(v))}(?![^\W_])", text, re.I))  # noqa: E731
    return any(_low(values.get(n)) != _low(old) and (says(old) or not alone(values.get(n) or "-")) for n, old in (skill.get("shown") or {}).items())


def no_such_part(skill: dict, values: dict[str, str]) -> bool:
    """Does the route type a part that a value does not have: the third number of "205/55"?"""
    return any(m.group(1) in values and not _filled(m, values) for st in skill.get("steps") or [] for m in _PLACE.finditer(str(st.get("value") or "")) if m.group(2))


def bad_transform(skill: dict, values: dict[str, str]) -> bool:
    """Preflight learned parameter transforms before opening a browser for replay.

    Rejects routes where a required part transform yields an empty string (``no_such_part``) or where a
    transformed ``fill`` targeting a ``type="number"`` input produces a non-numeric value.
    """
    if no_such_part(skill, values):
        return True
    for st in skill.get("steps") or []:
        if st.get("verb") != "fill":
            continue
        raw = str(st.get("value") or "")
        if not any(m.group(2) and m.group(1) in values for m in _PLACE.finditer(raw)):
            continue
        filled = fill_in(raw, values).strip()
        if not filled:
            return True
        if (st.get("target") or {}).get("type") == "number":
            norm = as_field("number", filled).strip()
            if not re.fullmatch(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?", norm):
                return True
    return False


def says_fixed(skill: dict, task: str) -> bool:
    """Does the task have the plain words the route was learned with ("the second laptop")? They are part of what it does."""
    return all(re.search(_bounded(_low(v)), _low(task)) for v in skill.get("fixed") or [])


def on_start(tab: Any) -> bool:
    """Is this still the page it started on? Its address may have led to another one ("/circle_area.php" to "/circle/")."""
    return _path_key(tab.url()) in (_path_key(tab.start_url), _path_key(getattr(tab, "began", tab.start_url)))


def as_typed(steps: list[dict]) -> bool:
    """Does the page work out its answer while one types, with nothing to press after it?"""
    return bool(steps) and steps[-1]["verb"] in ("fill", "choose") and not (steps[-1].get("after") or {}).get("url")


def same_step(a: dict, b: dict) -> bool:
    """The same action on the same element from the same page (what came of it may differ)."""
    ta, tb = a.get("target") or {}, b.get("target") or {}
    return (a.get("verb") == b.get("verb") and a.get("value") == b.get("value") and a.get("before") == b.get("before")
            and all(ta.get(k) == tb.get(k) for k in ("role", "name", "near", "within")))


def same_target(a: dict, b: dict) -> bool:
    """Are both steps about the same box? One may have been recorded after the page renamed it."""
    ta, tb = a.get("target") or {}, b.get("target") or {}
    return ta.get("frame") == tb.get("frame") and not ta.get("frame") and (
        ta.get("name") == tb.get("name") or bool(set(ta.get("cands") or []) & set(tb.get("cands") or [])))


COVERABLE = ("click", "press", "fill", "choose", "check", "uncheck")  # what a cookie notice over the page keeps one from
NOTICE_EL = 9999  # the number the button of a cookie notice gets on a replay, where nothing else is numbered


BROUGHT = "brought what the next step needs"  # how such a step passed: from there on the answer is read by the model
RESTED_S = 1.0  # so long nothing may have changed: what was typed may still be looked up while the button of the next step is there


def listed_for_another(steps: list[dict], i: int) -> bool:
    """Was what step ``i`` showed only a list for the value typed before it (Rembrandt's paintings, which came in while "Filters"
    was opened)? For another value it never shows again; then the next step says whether the route can go on. Not whether the page is about
    the new value: "No Vermeer here, see our favourites" has the same buttons. So no saved answer is read after it."""
    step, after = steps[i], steps[i].get("after") or {}
    nxt = steps[i + 1] if i + 1 < len(steps) else {}
    return step["verb"] in ("click", "press") and bool(after.get("appear")) and not after.get("url") and \
        any(s["verb"] in ("fill", "choose") for s in steps[:i]) and \
        nxt.get("verb") in ("click", "check", "choose", "fill") and bool((nxt.get("target") or {}).get("name")) and \
        not any(s.get(k) for s in (step, nxt) for k in ("sends", "commits", "asks"))


def brings(tab: Tab, step: dict, then: dict, values: dict[str, str], before_text: str, text: str) -> bool:
    """Is what the next step needs on the page now, and was it not there before? If the saved list named a value of the task,
    something new must name it as well: every product's page has an "Add to cart"."""
    name = _low(fill_in(then["target"]["name"], values))
    new = {_low(x) for x in _lines(text)} - {_low(x) for x in _lines(before_text)}
    named = {n: str(values.get(n) or "") for n in re.findall(r"\{(\w+)(?::\w+)?\}", " ".join(step["after"]["appear"]))}
    bare = lambda x: "".join(c for c in unicodedata.normalize("NFKD", x) if not unicodedata.combining(c))  # noqa: E731  # "Cezanne" is Cézanne
    return bool(name) and name in new and all(v and any(value_in(bare(x), {n: bare(v)}) for x in new if not x.startswith('box "')) for n, v in named.items()) and \
        bool(tab.resolve(fill_in(then["target"], values)).get("ok"))


def run_step(tab: Tab, step: dict, values: dict[str, str], *, check: bool,
             branches: list[dict] | None = None, ids_follow: bool = False, landed: tuple[str, str] | None = None,
             prev: dict | None = None, cleared: bool = False,
             on_miss: Callable[[Tab, dict], None] | None = None, then: dict | None = None) -> tuple[bool, str, dict]:
    """Do one saved step. With ``check`` the page must be where the step was recorded and must change as recorded.

    ``branches``: the same step as saved in other routes, with other outcomes (a wrong password lands somewhere else
    than a right one). When the page shows one of those outcomes instead, ``info["branch"]`` says which.
    ``landed``: the page a link was last followed to, as recorded and as it is now. ``prev``: the step before this one.
    ``then``: the step after this one, given when what this one showed was a list for the value typed first.
    """
    verb = step["verb"]
    info: dict[str, Any] = {}
    if check and step.get("before"):
        cur_u = tab.url()
        if not (_same_page(step["before"], landed, cur_u) or
                _path_matches(step["before"], cur_u, values, ids_follow=ids_follow)):
            ok = tab.wait_until(lambda u, _t: _same_page(step["before"], landed, u) or
                                _path_matches(step["before"], u, values, ids_follow=ids_follow), STEP_PRE_WAIT_S)
            if not ok:
                return False, "off_route", info
    sel = ""
    got = {}
    if step.get("target"):
        spec = fill_in(step["target"], values)
        spec["firm"] = {k: [_filled(m, values) for m in _PLACE.finditer(str(step["target"].get(k) or "")) if m.group(1) in values]
                        for k in ("name", "near") if k == "name" or step["target"].get("by_near")}
        # the pieces of its name with a number of the task in them, split as findAll splits them: "atsamd51", "no.2025", "1.0.2"
        pieces = [x.strip(".,") for x in re.split(r"[^a-z0-9.,]+", _low(_PLACE.sub(" ", str(step["target"].get("name") or ""))))]
        spec["must"] = [x for x in dict.fromkeys(pieces) if any(re.search(rf"(?<!\d){re.escape(n)}(?!\d)", x) for n in tab.said_numbers)]
        goes, chosen = (step.get("after") or {}).get("url") or "", chosen_by_task(step)
        spec["last_first"] = bool(re.fullmatch(r"\{\w+:surname\}", str(step["target"].get("name") or "")))
        spec["sure"] = chosen and bool(_PLACE.search(goes))  # the address it opens names the thing: a wrong one is seen at once
        # a picture has no words to go by: its whole address says what it is
        if verb == "click" and spec.get("role") == "link" and not spec.get("within") and _PLACE.search(
                goes if chosen or not spec.get("name") else goes.partition("?")[0]):
            # a card whose words run on ("Betta splendensSiamese Fighting Fish"): only its address names the thing
            spec["goes"], spec["goes_first"] = fill_in(goes, values), not chosen
        if prev and prev["verb"] in ("fill", "choose") and "{" in str((prev.get("target") or {}).get("name") or ""):
            spec["box_varies"] = True  # another value, another box: where the button stood among its like says nothing
        if step.get("leads"):
            spec["goes"], spec["goes_first"] = fill_in(step["leads"], values), True
            spec["numbered"] = True
        if verb == "choose" and "{" in str(step.get("value") or ""):
            spec["option"] = fill_in(step["value"], values)
        waiting = True
        miss_fired = False
        start = changed = time.monotonic()
        seen = None
        while True:
            if verb == "press" and prev and prev["verb"] == "fill" and same_target(prev, step) and tab.focused(
                    str(fill_in(prev.get("value") or "", values))):
                got = {"ok": True, "sel": "", "how": "focused"}  # Enter, in the box just typed in, however it is drawn now
                break
            got = tab.resolve(spec)
            if got.get("ok"):
                break
            if waiting and verb == "click" and spec.get("role") in ("option", "menuitem") and prev and prev["verb"] == "fill":
                tab.fresh_offers(str(fill_in(prev.get("value") or "", values)))
            waiting = False
            now, face = time.monotonic(), tab.state()
            if face != seen:
                seen, changed = face, now
            if on_miss is not None and not miss_fired and now - start >= STILL_S and now - changed >= STILL_S and not tab.loading():
                miss_fired = True
                with contextlib.suppress(Exception):
                    on_miss(tab, spec)
            # nothing has moved for a while and nothing is on its way: it will not come
            idle = now - start > 1.2 and now - changed > 1.0 and not tab.loading()
            if now - start > 4.0 or idle:
                break
            tab.on(lambda t: t.wait_for_timeout(150))
        info["how"] = got.get("how")
        if not got.get("ok"):
            return False, ("target_ambiguous" if got.get("n", 0) > 1 else "target_missing"), info
        sel = got["sel"]
    value = fill_in(step.get("value") or "", values)
    if verb == "fill" and not str(value).strip() and _PLACE.search(str(step.get("value") or "")):
        return False, "value_missing", info  # the part of the value that was typed is not in this one
    if step.get("value_from_page"):
        value = tab.read_source(step["value_from_page"]) or ""
        if not value:
            return False, "value_missing", info
    sel2 = drop_text(value) if verb == "drag" and not step.get("target2") else ""
    if step.get("target2"):
        got2 = tab.resolve(fill_in(step["target2"], values))
        if not got2.get("ok"):
            return False, ("target_ambiguous" if got2.get("n", 0) > 1 else "target_missing"), info
        sel2 = got2["sel"]
    if check and verb == "wait" and step.get("after"):
        # Wait for what the wait was for. If that shows already it says nothing about what is still loading: take the time.
        if check_after(step, *tab.state(), values, ids_follow):
            tab.act(verb, "", step.get("value") or "")
            return True, "", info
        ok = tab.wait_until(lambda u, t: check_after(step, u, t, values, ids_follow), STEP_POST_WAIT_S)
        return ok, "" if ok else "no_change", info
    before_url, before_text = tab.state() if check and step.get("after") else ("", "")
    if check and verb in ("click", "fill", "choose", "check", "uncheck", "press") and not got.get("to"):
        tab.ready()  # a link needs no script to work
    stands = check and bool(step.get("after")) and not step["after"].get("url") and verb in ("click", "choose", "check") and tab.stands(sel, verb, str(value))
    if stands:  # the open tab, the choice the page starts with: nothing has to change
        info["stood"] = True
    try:
        tab.act(verb, sel, value, sel2, cleared=cleared, calendar=step.get("calendar") or "")
    except Gone:  # drawn again since it was found (suggestions came in under the search box): find it once more
        got = tab.resolve(spec) if sel else {}
        if not got.get("ok"):
            return False, "target_missing", info
        tab.act(verb, got["sel"], value, sel2, cleared=cleared, calendar=step.get("calendar") or "")
    except PageError as exc:  # a cookie notice that was not there when the route was saved
        shut = verb in COVERABLE and sel and not spec.get("frame") and str(exc).startswith("covered by") and tab.way_out(sel, NOTICE_EL)
        if not shut:
            raise
        tab.act("click", f'[data-compass-i="{NOTICE_EL}"]', "")
        info["closed"] = shut.get("name")
        before_url, before_text = tab.state() if check and step.get("after") else ("", "")
        tab.act(verb, sel, value, sel2, cleared=cleared, calendar=step.get("calendar") or "")
    if not check:
        return True, "", info
    if verb == "fill":
        got_v = tab.value_of(sel) if tab.chose_in != sel else None
        if got_v is not None and _low(got_v[0]) not in (_low(value), _low(as_field(got_v[1], value))) and not _own_marks(got_v[0], value) and not (
                tab.day_in == sel and any(re.search(rf"(?<!\d)0?{d.day}(?!\d)|^$", got_v[0]) for d in _days(value))):  # picked in a calendar: the box has its own form
            return False, "value_mismatch", info
    elif verb == "choose":
        got_v = tab.value_of(sel) if tab.chose_in != sel else None  # a list the page draws shows its choice in its own way
        if got_v is not None and not any(_low(value) == _low(own) or same_option(text, value, True)
                                         for text, own in zip(got_v[0].split("\n"), got_v[1].split("\n"))):
            return False, "value_mismatch", info
        tab.codes |= {k: got_v[1] if got_v else "" for k in step.get("code_in") or []}
    elif verb in ("check", "uncheck"):
        got_v = tab.value_of(sel)
        if got_v is not None and got_v[0] != ("true" if verb == "check" else "false"):
            return False, "value_mismatch", info
        if got_v is None and step.get("after"):  # redrawn: the recorded change must show instead
            if not tab.wait_until(lambda u, t: check_after(step, u, t, values, ids_follow, before_text), STEP_POST_WAIT_S,
                                  quiet_s=2.0):
                info["observed_after"] = observed_change(before_url, before_text, *tab.state())
                return False, "no_change", info
    elif step.get("after") and not stands:
        alts = [b for b in branches or [] if b.get("after")]
        hit: list[int] = []
        link = got.get("to") or "" if verb == "click" and chosen_by_task(step) and step["after"].get("url") else ""
        banner = verb == "click" and not chosen_by_task(step) and not step["after"].get("url") and bool(
            DISMISS.search(str((step.get("target") or {}).get("name") or "")))

        rest: list[Any] = ["", time.monotonic()]  # the text of the page, and since when

        def landed(u: str, t: str) -> bool:
            if check_after(step, u, t, values, ids_follow, before_text):
                hit.append(-1)
                return True
            if link and went_to(link, step["after"]["url"], before_url, u, values, str(spec.get("name") or "")) and tab.status() < 400:
                info["landed"] = (step["after"]["url"], u)
                return True
            for j, b in enumerate(alts):
                if check_after(b, u, t, values, ids_follow, before_text):
                    hit.append(j)
                    return True
            if then and t != rest[0]:
                rest[:] = t, time.monotonic()
            elif then and time.monotonic() - rest[1] >= RESTED_S and not tab.loading() and brings(tab, step, then, values, before_text, t):
                info["how"] = BROUGHT
                return True
            # a banner is dealt with once its button is gone: what shows then may be another advert each time
            return banner and not tab.resolve(spec).get("ok")
        # Enter in a box that offers as one types does nothing until its offers are in: once more, then
        again = verb == "press" and re.fullmatch(r"enter", str(value or "Enter"), re.I) and (step.get("target") or {}).get("role") == "combobox" and not (
            step.get("commits") or step.get("sends")) and prev and prev["verb"] == "fill"
        came = tab.wait_until(landed, STEP_POST_WAIT_S, quiet_s=1.0 if again else 2.0)
        if not came and again and tab.focused(str(fill_in(prev.get("value") or "", values))):
            tab.act(verb, sel, value, sel2)
            info["again"] = True
            came = tab.wait_until(landed, STEP_POST_WAIT_S, quiet_s=2.0)
        if not came:
            info["observed_after"] = observed_change(before_url, before_text, *tab.state())
            return False, "no_change", info
        wants = dict(parse_qsl(urlsplit(step["after"].get("url") or "").query))
        if any(wants.get(k) == "{*}" and k in tab.codes and v != tab.codes[k] for k, v in parse_qsl(urlsplit(tab.url()).query, keep_blank_values=True)):
            return False, "no_change", info  # it went on with another choice than the one just made
        if hit and hit[-1] >= 0:
            info["branch"] = (branches or []).index(alts[hit[-1]])
    return True, "", info


# ---- what a saved route looks like -------------------------------------------------------------------------------------

def _ctx_rx(text: str, said: Collection[str] = ()) -> str:
    """Literal context, except that numbers may differ (a count, a date, "3.6 - 4" and "2.7 - 2.8") and spaces may vary.
    ``said``: numbers the task itself names: "the revenue for 2024" is not in the line of 2025."""
    out = []
    for part in re.split(r"(\d+(?:[.,]\d+)*)", squash(text)):
        out.append(r"\d+(?:[.,]\d+)*" if part[:1].isdigit() and part.replace(",", "") not in said else r"\s*".join(re.escape(w) for w in part.split(" ")) if part.strip() else r"\s*")
    return "".join(out)


# "4 days ago" beside the answer is "3 weeks ago" or "yesterday" the next time.
_AGE = re.compile(r"\b(?:(?:about |over |almost )?(?:\d+|an?) ?(?:s|m|h|d|w|mo|y|sec|min|hr|second|minute|hour|day|week|month|year)s? ago|just now|yesterday|last (?:week|month|year))\b", re.I)


def _context_rx(template: str, values: dict[str, str], *, vary: bool, side: str, said: Collection[str] = ()) -> str:
    """``_ctx_rx`` for a learned context with ``{gaps}``: the task's values must be there as they are (409 is not any
    number), and a space between a word and the answer stays one ("409 Conflict" is not "4xx Client error")."""
    out = []
    for i, piece in enumerate(re.split(r"(\{\w+(?::\w+)?\}|\{\*\}|\{\*:day\})", template)):
        if piece == "{*:day}":
            out.append(r"\b(?:(?:mon|fri|sun)(?:day)?|tue(?:s(?:day)?)?|wed(?:nesday)?|thu(?:r(?:s(?:day)?)?)?|sat(?:urday)?)\b")
        elif piece == "{*}":
            out.append(r"[^\n]{1,60}?")
        elif i % 2 and fill_in(piece, values) != piece:
            out.append(r"\s*".join(re.escape(w) for w in fill_in(piece, values).split()))
        elif vary and _AGE.search(piece):
            ages = [_ctx_rx(x, said) for x in _AGE.split(piece)]
            out.append((r"\s*" if piece[:1].isspace() else "") + (r"\s*(?:" + _AGE.pattern + r"|(?:on )?[a-z]{3} \d{1,2}(?:, \d{4})?)\s*").join(ages) + (r"\s*" if piece[-1:].isspace() else ""))
        elif vary:
            out.append((r"\s*" if piece[:1].isspace() else "") + _ctx_rx(piece, said) + (r"\s*" if piece[-1:].isspace() else ""))
        else:
            out.append(r"\s*".join(re.escape(w) for w in re.split(r"\s+", piece)))
    edge = squash(fill_in(template, values))
    if side == "pre" and template[-1:].isspace() and edge[-1:].isalnum():
        out.append(r"(?<=\s)")
    if side == "post" and template[:1].isspace() and edge[:1].isalnum():
        out.insert(0, r"(?=\s)")
    return "".join(out)


_PINNED = re.compile(r"/\d+/[^/?]*\{\w+(?::\w+)?\}[^/?]*/?(?:[?#]|$)|/\d+[-_.]\{\w+(?::\w+)?\}|\{\w+(?::\w+)?\}[-_.](?:\w-?)?\d+(?:[/?.]|$)")


def whole_at(part: str, line: str) -> int:
    """Where ``part`` stands in ``line`` without cutting a number short ("1" is not in "Ammo: 16", nor "9" in "0.9 m"), or -1."""
    part, line = _low(part), _low(line)
    group = bool(re.match(r"\d{3}(?!\d)", part))  # "849" in "8,849"
    at = line.find(part) if part else -1
    while at >= 0:
        before, after = line[:at], line[at + len(part):]
        month_year = bool(re.fullmatch(r"(?:19|20)\d\d", part) and re.search(r"(?<![\d.])(?:0?[1-9]|1[0-2])\.$", before) or
                          re.fullmatch(r"0?[1-9]|1[0-2]", part) and re.match(r"\.(?:19|20)\d\d(?!\d)", after))
        if not (part[0].isdigit() and re.search(r"\d,?$" if group else r"\d$", before)) and \
                not (part[-1].isdigit() and re.match(r"\d|,\d{3}(?!\d)", after)) and \
                not (part.isdigit() and not month_year and (re.search(r"(?<![\d.])\d+\.$", before) and not re.match(r"\.\d", after) or  # "9" in "0.9 m" or "S60.9", not in "27.9.2005"
                                                            re.match(r"\.(?!0+(?!\d))\d+(?!\.?\d)", after) and not re.search(r"\d\.$", before))):
            return at
        at = line.find(part, at + 1)
    return -1


def cuts_a_word(part: str, line: str) -> bool:
    """Does ``part`` stand in ``line`` only as a piece of a longer word ("USH" in "Ushuaia")? Words that a page runs together
    ("CountryFrance") are whole ones."""
    part, line = squash(part), squash(line)
    spots = [m.start() for m in re.finditer(re.escape(part), line, re.I)] if re.search(r"[A-Za-z]", part) else []

    def cut(left: str, right: str) -> bool:
        return bool(re.fullmatch(r"[A-Za-z]{2}", left + right)) and not (left.islower() and right.isupper())
    return bool(spots) and all(cut(line[max(0, i - 1):i], line[i:i + 1]) or cut(line[i + len(part) - 1:i + len(part)], line[i + len(part):i + len(part) + 1])
                               for i in spots)


def without_unit(answer: str, evidence: str) -> str:
    """"297" for "297 mm" when the line has the number and the unit apart ("297 x 420 mm"), else the answer as it is."""
    m = re.fullmatch(r"(\d[\d.,]*)\s*([^\W\d_][^\d]{0,14})", squash(answer))
    if not m or _low(answer) in _low(evidence) or whole_at(m.group(1), evidence) < 0 or \
            not re.search(r"(?<!\w)" + re.escape(_low(m.group(2))) + r"(?!\w)", _low(evidence)):
        return answer
    return m.group(1)


def pinned(address: str, start_url: str) -> bool:
    """Does a number beside the task's word decide which page this is (``/element/76/{name}``)? Such a site shows number 76
    whatever the word says, so the address is good for this one thing only."""
    m = _PINNED.search(_path_key(address))
    return bool(m) and not any(n in re.findall(r"\d+", start_url) for n in re.findall(r"\d+", _PLACE.sub("", m.group(0))))


def numbered_page(went: str, start_url: str, params: dict[str, str]) -> str:
    """An address the model went to by itself that names the thing beside a number of the site's own
    ("/card/blue-eyes-white-dragon-7485"). The page it came from has the link, so another thing's number can be read there."""
    to = templatize(went, params, url=True)
    if "?" in to or "#" in to or not any(len(str(params.get(n) or "")) > 3 for n in re.findall(r"\{(\w+)(?::\w+)?\}", to)):
        return ""
    rest = _own_number(to)
    return rest if pinned(to, start_url) and "~0~" in rest else ""


_OWN_NUMBER = re.compile(r"(\{\w+(?::\w+)?\})|(?<=/)\d+(?=[/_.-])|(?<=[-_.])\d+(?=$|[/.])")


def _own_number(address: str) -> str:
    host = _ORIGIN.match(address)
    at = host.end() if host else 0
    return address[:at] + _OWN_NUMBER.sub(lambda m: m.group(1) or "~0~", address[at:])


def numbered_link(target: dict, went: str, start_url: str, params: dict[str, str]) -> str:
    """Where a link leads whose own words do not say what the task names ("Ga", "Read more"), when its address does, beside a
    number ("/element/31/gallium"). Another thing's link then has its own number: the page says which. Else ""."""
    if target.get("role") != "link" or chosen_by_task({"target": target}):
        return ""
    to = templatize(went, params, url=True)
    if not pinned(to, start_url) or "?" in to:
        return ""
    return _own_number(to)


_QUOTES = "\"'\u201c\u201d\u201e\u2018\u2019\u00ab\u00bb"
_PAIRS = {'"': '"', "\u201c": "\u201d", "\u201e": "\u201c", "\u00ab": "\u00bb", "(": ")", "[": "]"}


def in_a_pair(spec: dict[str, Any], task: str, params: dict[str, str]) -> bool:
    """Did the answer stand in quotes or brackets right after a label the task asks for, with a sentence behind it that is about
    this one thing (``Means "brave lion", derived from the Old German elements ...``)? Then the pair says where it ends."""
    pre, post = squash(spec.get("pre")), squash(spec.get("post"))
    return len(pre) > 1 and _PAIRS.get(pre[-1]) == post[:1] != "" and len(post.split()) > 5 and "{" not in pre and names_it(pre[:-1], task, params)


def make_answer_spec(answer: str, evidence: str, final_text: str, params: dict[str, str],
                     start_text: str = "", el: dict | None = None) -> dict[str, Any]:
    spec = _answer_spec(answer, evidence, final_text, params, start_text)
    if el and el.get("sel"):
        spec["el"] = {"attr": "text", **el}
    return spec


def _answer_spec(answer: str, evidence: str, final_text: str, params: dict[str, str],
                 start_text: str = "") -> dict[str, Any]:
    """How a replay reads the answer back.

    The proving line is kept whole: a replay must find a line of the same shape, never just the words somewhere
    inside a longer line (pages quote their own messages in instructions). ``fresh``: the line was not on the start
    page, so finding it there again on a replay proves nothing.
    """
    answer, evidence = squash(answer), squash(evidence)
    line = next((x for x in _lines(final_text) if _low(evidence) and _low(evidence) == _low(x)), "") or \
        next((x for x in _lines(final_text) if _low(evidence) and _low(evidence) in _low(x)), evidence)
    fresh = _low(line) not in {_low(x) for x in _lines(start_text)}
    if answer and _low(answer) in _low(line) and _low(answer) != _low(line):
        i = max(whole_at(answer, line), 0) or _low(line).index(_low(answer))
        pre, post = line[:i], line[i + len(answer):]
        if len(squash(pre)) + len(squash(post)) >= 3:
            spec = {"kind": "pattern", "pre": templatize(pre, params), "post": templatize(post, params),
                    "answer": templatize(answer, params), "fresh": fresh}
            # "1 James Linda": what stands beside the answer is not its name but more data, which another page has in
            # another row. A row of three cells or more, or a line that starts with its rank, is no proof by itself.
            cells = next((x.count("\t") + 1 for x in str(final_text or "").split("\n") if _low(x) == _low(line)), 1)
            # Nor is a year that every row of the page has: "Collingwood 4.8 10.13 14.17 101 26-Sep-{year} Att:" is any match of theirs.
            data = len(re.findall(r"\d[\d.,]*", _PLACE.sub(" ", spec["pre"]))) > 2
            names = [n for n in dict.fromkeys(m[1] for m in _PLACE.finditer(spec["pre"] + " " + spec["post"])) if not (
                data and re.fullmatch(r"[\d.,]+", str(params.get(n))) and not spec["pre"].startswith("{" + n) and
                sum(value_in(x, {n: str(params[n])}) for x in _lines(final_text)) > 3)]
            if (cells > 2 or data and "{" in spec["pre"] + spec["post"] or re.match(r"\W{0,2}\d+[.):]?\s", pre)) and not names:
                spec["row"] = True
            return spec
    return {"kind": "literal", "line": templatize(line, params), "answer": templatize(answer or line, params), "fresh": fresh}


def title_beside(spec: dict[str, Any], task: str, params: dict[str, str]) -> str:
    """The name of a thing the task gives that stands before the answer in its line ("The Murder on the Links (1923)"), when
    the model did not call it a value. Left a plain word it would tie the route to this one book."""
    if spec.get("kind") != "pattern":
        return ""
    words = re.findall(r"[^\W_]+(?:['\u2019-][^\W_]+)*", _PLACE.sub(" \n ", spec.get("pre") or "").split("\n")[-1])
    rest = _URL_IN_TEXT.sub(" \n ", task)
    for n in range(min(len(words), len(rest.split())), 1, -1):  # a line may be a whole description
        for i in range(len(words) - n + 1):
            name = " ".join(words[i:i + n])
            if name in rest and sum(w[0].isupper() for w in words[i:i + n]) >= 2 and len(re.findall(_bounded(name), rest)) == 1 and not any(
                    _low(name) in _low(v) or _low(v) in _low(name) for v in params.values()):
                if squash(spec["pre"]).endswith(name + ":"):
                    return ""  # "Listing Date: 25 January 1954" says what it is, whatever it is about
                return name
    return ""


def asked_for(label: str, task: str, params: dict[str, str]) -> bool:
    """Does the task ask for what this label names ("rarity" for "Rarity:")? Other words beside an answer may be data."""
    words = re.findall(r"[^\W\d_]{3,}", _low(re.sub(r"\{[^{}]*\}", " ", templatize(task, params))))
    return any(w[:5] == x[:5] for w in re.findall(r"[^\W\d_]{3,}", _low(label)) if len(w) > 3 or w not in _PLAIN for x in words) or bool(m := _month(label.strip(". "))) and any(_month(x) == m for x in words)  # "Jul" for July


def names_it(label: str, task: str, params: dict[str, str]) -> bool:
    """Is this label, for the most part, what the task asks for ("Total interest" for "how much interest in total")? One
    word in common is not enough, unless it is the whole label."""
    if "{" in label or not asked_for(label, task, params):
        return False
    words = [w for w in re.findall(r"[^\W\d_]{3,}", _low(label)) if w not in _PLAIN]
    asked = re.findall(r"[^\W\d_]{3,}", _low(re.sub(r"\{[^{}]*\}", " ", templatize(task, params))))
    return bool(words) and 2 * sum(any(w[:5] == x[:5] for x in asked) for w in words) >= len(words) + (len(words) > 1)


def telling_line(answer: str, evidence: str, text: str, task: str, params: dict[str, str], start_text: str = "") -> str:
    """The line to know the answer by. The proof may be any line that holds it ("He forgave sinners"); when another one says
    what the task asks about what it names ("The past tense of forgive is forgave."), a page about something else has that one too."""
    def says(line: str) -> tuple[bool, int]:
        i = whole_at(answer, line)
        rest = templatize(line[:i], params) + " \n " + templatize(line[i + len(answer):], params)
        words = {w[:5] for w in re.findall(r"[^\W\d_]{4,}", _low(re.sub(r"\{[^{}]*\}", " ", rest)))}
        return "{" in rest, sum(asked_for(w, task, params) for w in words)
    if len(answer) < 2 or whole_at(answer, evidence) < 0 or _low(answer) == _low(evidence):
        return evidence
    def glued(line: str) -> bool:
        """Part of a name in some code ("HttpStatusCode.Conflict"), which writes it in its own way."""
        i = whole_at(answer, line)
        return bool(re.search(r"\w[.:_/$-]?$", line[:i])) or bool(re.match(r"[.:_/$-]?\w", line[i + len(answer):]))
    named, asked = says(evidence)
    if re.search(r"[^\W\d_]{3}", answer) and glued(evidence):  # better the heading that has just the task's value and the answer
        own = [x for x in dict.fromkeys(_lines(text)) if whole_at(answer, x) >= 0 and not glued(x) and says(x)[0] and
               not re.search(r"\w", re.sub(r"\{[^{}]*\}", "", templatize(_low(x).replace(_low(answer), " ", 1), params)))]
        if own:
            return own[0]
    # "What is 36 percent of 45": the answer is in it by chance, and so is another sum
    strange = re.findall(r"\d+", re.sub(r"\{[^{}]*\}", " ", templatize(_low(evidence).replace(_low(answer), " ", 1), params)))
    if named or asked and not strange:
        return evidence
    old = {_low(x) for x in _lines(start_text)}
    lines = [x for x in dict.fromkeys(_lines(text)) if len(x) <= 200 and "?" not in x and _low(x) not in old and whole_at(answer, x) >= 0]
    best = max(lines, key=lambda x: (min(says(x)), says(x)[1], -len(x)), default="")
    return best if best and says(best)[0] and says(best)[1] else evidence


def line_below(answer: str, evidence: str, text: str) -> tuple[str, str] | None:
    """The label and the line under it, when the proof the model gave runs over both ("AphiaID" / "137102 (urn:...)")."""
    answer, evidence, lines = _low(answer), _low(evidence), _lines(text)
    if not answer or any(evidence in _low(x) for x in lines):
        return None
    for above, line in zip(lines, lines[1:]):
        if answer in _low(line) and evidence.startswith(_low(above) + " ") and answer not in _low(above) and len(above) <= 40 and \
                not re.search(r"\d", above) and (evidence[len(_low(above)):].strip(" :") in _low(line)):
            return above, line
    return None


def labels_of(answer: str, text: str) -> list[tuple[str, str]]:
    """The lines above and under each place where the answer is a line of its own ("$338.00" is the price, the subtotal and
    under "Grand Total"), as (side, line): those above first, short ones without a number only."""
    lines = _lines(text)
    at = [i for i, x in enumerate(lines) if _low(x) == _low(answer)]
    got = [(side, lines[i + step]) for side, step in (("above", -1), ("under", 1)) for i in at if 0 <= i + step < len(lines)]
    return [(side, x) for side, x in dict.fromkeys(got) if len(x) <= 40 and re.search(r"[^\W\d_]{3}", x) and not re.search(r"\d", x)]


def lines_around(answer: str, text: str, params: dict[str, str]) -> dict[str, str]:
    """The short lines without a number right above and under the answer, where it is a line of its own ("California Gull" /
    "State Bird"). Either may be its label."""
    lines = _lines(text)
    at = [i for i, x in enumerate(lines) if _low(x) == _low(answer)]
    if len(at) != 1:
        return {}
    near = {"above": at[0] - 1, "under": at[0] + 1}
    return {k: templatize(lines[i], params) for k, i in near.items() if 0 <= i < len(lines) and len(lines[i]) <= 40 and
            re.search(r"[^\W\d_]{3}", lines[i]) and not re.search(r"\d", lines[i])}


def out_of_place(around: dict[str, str], value: str, text: str, values: dict[str, str], task: str, *, row: bool = False) -> bool:
    """Does what stood beside the learned answer show that ``value``, read in its place on another page, is something else?
    So it does when that line is now beside another value, or is gone though the task asks for it by name. In the ``row``
    of what the task names only a label it asks for counts: what stands under the answer is often the next row."""
    lines = [_low(x) for x in _lines(text)]
    at = [i for i, x in enumerate(lines) if x == _low(value)]
    asked = set(re.findall(r"[^\W\d_]{3,}", _low(task)))
    for side, step in (("above", -1), ("under", 1)):
        label = _low(fill_in(around.get(side) or "", values))
        if not at and not row and label in lines and set(re.findall(r"[^\W\d_]{3,}", label)) <= asked:
            return True  # the answer stood under the name the task asks for; this is a cell in some table
        if not at or not label or any(0 <= i + step < len(lines) and lines[i + step] == label for i in at):
            continue
        if (label in lines and not row) or set(re.findall(r"[^\W\d_]{3,}", label)) <= asked:
            return True
    return False


def said_aside(spec: dict[str, Any], line: str, text: str, params: dict[str, str]) -> str:
    """How the line right under the answer's goes on when it begins alike and has no number, where the answer is one: "Your BMI
    is 25.9", then "Your BMI is in the overweight category"."""
    if spec.get("kind") != "pattern" or not re.search(r"\d", spec["answer"]) or not re.search(r"[^\W\d_]{3}", spec["pre"]):
        return ""
    under = read_answer({**spec, "fresh": False}, line_under([line, 1], text, {}), params)[0] or ""
    return " ".join(w[:2]) + " " if len(w := _low(under).split()) > 2 and not re.search(r"\d", under) else ""


def place_under(spec: dict[str, Any], text: str, params: dict[str, str]) -> list | None:
    """Where the answer's line stands when others look like it: so many lines under the nearest one that the page has only
    once ("1986 World Series"). Good for the same task again, not for other values: 1987 may name the loser first."""
    every: list[str] = []
    if spec.get("kind") != "pattern" or not read_answer(spec, text, params, every_one=every)[0] or len({_low(x) for x in every}) < 2:
        return None
    lines = [_low(x) for x in _lines(text)]
    own = _low(fill_in(spec["pre"] + spec["answer"] + spec["post"], params))
    if lines.count(own) != 1:
        return None
    at = lines.index(own)
    k = next((k for k in range(1, 6) if at >= k and lines.count(lines[at - k]) == 1), 0)
    return [templatize(_lines(text)[at - k], params), k] if k else None


def _said_of(line: str) -> str:
    """What a line in a card is about: its label ("artist" for "Artist: George Stubbs"), or all of it."""
    return _low(line.partition(":")[0] if re.match(r"[^\W\d_][^:]{1,30}: ?\S", line) else line)


def card_under(spec: dict[str, Any], text: str, params: dict[str, str], searched: set[str]) -> list | None:
    """Where in the card of a name from the task the answer's line stands ("Whistlejacket", "Artist: George Stubbs", "Date
    made: About 1762"): the name, how many lines under it, and what the lines between are about. Only in a list of cards:
    other lines look like the answer's, or the name was ``searched`` for. A page about one thing has other rules."""
    if spec.get("kind") != "pattern" or _PLACE.search(spec["pre"] + spec["post"]):
        return None
    every: list[str] = []
    read_answer(spec, text, params, every_one=every)
    if len({_low(x) for x in every}) < 2:
        params = {n: v for n, v in params.items() if n in searched}
    own = _low(spec["pre"] + spec["answer"] + spec["post"])
    lines = [_low(x) for x in _lines(text)]
    for k in range(1, 5):
        for name, value in params.items():
            at = [i for i, x in enumerate(lines) if x == _low(value) and lines[i + k:i + k + 1] == [own]] if re.search(r"[^\W\d_]{3}", value) else []
            card = ["{" + name + "}", k, [_said_of(x) for x in _lines(text)[at[0] + 1:at[0] + k]]] if at else None
            if card and _low(read_card(spec, card, text, params)[0]) == _low(spec["answer"]):
                return card
    return None


_YEAR = re.compile(r"(?<!\d)[12]\d{3}(?!\d)")


def read_card(spec: dict[str, Any], card: list, text: str, values: dict[str, str]) -> tuple[str | None, str]:
    lines, name = _lines(text), _low(fill_in(card[0], values))
    got = {}
    for i, x in enumerate(lines[:-card[1]]):
        if _low(x) == name and [_said_of(y) for y in lines[i + 1:i + card[1]]] == card[2]:
            answer, line = read_answer({**spec, "fresh": False}, lines[i + card[1]], values)
            if answer and (not _YEAR.fullmatch(spec.get("answer") or "") or _YEAR.search(answer)):  # "1889-1946"; "1919-22" is when a picture was made
                got[_low(answer)] = answer, line
    return next(iter(got.values())) if len(got) == 1 else (None, "")


def line_under(place: list, text: str, values: dict[str, str]) -> str:
    lines = _lines(text)
    at = [i for i, x in enumerate(lines) if _low(x) == _low(fill_in(place[0], values))]
    return lines[at[0] + place[1]] if len(at) == 1 and at[0] + place[1] < len(lines) else ""


def named_over(line: str, text: str, task: str, params: dict[str, str]) -> list | None:
    """The line right over the answer's, when it says in the task's own words which one it is: the "Grand Final" over one of a
    season's matches. Elsewhere the same teams may stand in another match. As for ``line_under``."""
    lines, own = [_low(x) for x in _lines(text)], _low(line)
    over = lines[lines.index(own) - 1] if lines.count(own) == 1 and lines[0] != own else ""
    words = set(re.findall(r"[^\W\d_]+", over))
    asked = set(re.findall(r"[^\W\d_]+", _low(_PLACE.sub(" ", templatize(task, params)))))
    return [over, 1] if words <= asked and not re.search(r"\d", over) and any(len(w) > 3 for w in words) and lines.count(over) == 1 and not value_in(over, params) else None


_NEWEST = re.compile(r"\b(?:latest|newest|most recent)\b", re.I)


def on_top(spec: dict[str, Any], text: str, values: dict[str, str]) -> tuple[str, str] | None:
    """"The latest" of several lines alike is the first of them ("ada released this ..."). Not when a line that says the same of
    another name comes before it: that one is the latest."""
    if spec.get("kind") != "pattern":
        return None
    words = re.findall(r"[^\W\d_]{2,}", _PLACE.sub(" ", _AGE.sub(" ", spec["pre"])))[-2:]
    alike = [x for x in _lines(text) if re.search(r"\b" + r"\W+".join(words) + r"\b", x, re.I)] if len(words) == 2 else []
    got, line = read_answer(spec, alike[0], values) if alike else (None, "")
    return (got, line) if got else None


_NOTES = re.compile(r"(?:\[\d+\])+$")  # footnote marks at the end of a line ("8,849 m[1][2]"): each page has its own


def _but_one_name(spec: dict[str, Any], lines: list[str], values: dict[str, str]) -> tuple[str | None, str]:
    """The learned line with one proper name in it changed: "81 - Japanese country code must be dialed next" learned for
    Japan, "354 - Icelandic country code ..." for Iceland. Only a long line, a number, and a single such line will do."""
    sides = {k: _NOTES.sub("", spec.get(k) or "") if k == "post" else spec.get(k) or "" for k in ("pre", "post")}
    words = re.findall(r"[^\W\d_]+", _PLACE.sub(" ", sides["pre"] + " " + sides["post"]))
    if len(words) < 6 or not re.fullmatch(r"[\d.,]+", spec.get("answer") or "") or spec.get("row"):
        return None, ""
    got: dict[str, str] = {}
    for name in {w for w in words if len(w) > 3 and w[0].isupper() and w[1:].islower() and words.count(w) == 1}:
        rx = re.compile("^" + r"\s*(\S.*?)\s*".join(
            _context_rx(re.sub(r"\b" + name + r"\b", "\ue000", sides[k]), values, vary=False, side=k) for k in ("pre", "post")
        ).replace("\ue000", r"[^\W\d_]+(?:[ -][^\W\d_]+){0,2}") + "$", re.I)
        for line in lines:
            m = rx.match(line)
            if m and re.fullmatch(r"[\d.,]+", m.group(1).strip()):
                got[m.group(1).strip()] = line
    return next(iter(got.items())) if len(got) == 1 else (None, "")


_MONTH = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?"
_A_DAY = re.compile(rf"(?:\b(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)[a-z]*\.?,? )?\b(?:{_MONTH} \d{{1,2}}|\d{{1,2}} {_MONTH}),? \d{{4}}\b")


_A_CODE = re.compile(r"(?<![\w{:-])(?-i:(?=[A-Z]*\d)(?!\w*(?:19|20)\d\d)[A-Z][A-Z\d]{4,})(?![\w}-])")  # "M03BX02", no "Q1-2025"


def _another_one(spec: dict[str, Any], lines: list[str], values: dict[str, str]) -> tuple[str, str] | None:
    """The learned line with what belongs to another one beside the answer: another day ("First published Fri Jan 17, 1997; substantive
    revision Tue Aug 26, 2025"), if the answer is a day too (the March price is not the one of August), or another code before the name that the task gives ("M03BX02 tizanidine 12 mg O"). Nothing that the task
    says itself, and only a line with words of its own that is the one of its kind: a list has a day in every row."""
    sides = {k: _NOTES.sub("", spec.get(k) or "") if k == "post" else spec.get(k) or "" for k in ("pre", "post")}
    both, said = sides["pre"] + " " + sides["post"], set(spec.get("said") or ())
    for its, sure in ((_A_DAY, len(re.findall(r"[^\W\d_]{3,}", _A_DAY.sub(" ", both))) > 1 and bool(_A_DAY.fullmatch(str(spec.get("answer") or "")))), (_A_CODE, bool(_PLACE.search(both)))):
        own = its.findall(both)
        if len(own) != 1 or not sure or spec.get("row") and its is _A_DAY or set(re.findall(r"\d+", own[0])) & said:
            continue
        rx = re.compile("^" + r"\s*(\S.*?)\s*".join(_context_rx(its.sub("\ue000", sides[k]), values, vary=False, side=k) for k in ("pre", "post"))
                        .replace("\ue000", its.pattern) + "$", re.I)
        got = {line: m[1].strip() for line in lines if (m := rx.match(line))}
        if len(got) == 1:
            return next((v, x) for x, v in got.items())
    return None


_FACT_START = r"(?:(?<![^\W_])|(?<=[a-z\d])(?=[A-Z]))"  # a new word, or the capital in "465gCalories"


def _parts(text: str, heads: list, kind: str) -> list[tuple[int, int, str]]:
    """The parts of the page that a heading of one kind begins: first line, the line after the last, and the heading."""
    lines, at, found = [_low(x) for x in _lines(text)], 0, []
    for k, said in heads:  # a heading may show as several lines ("Upcoming bank holidays" / "2027")
        want = _low(said)
        hit = next(((i, m) for i in range(at, len(lines)) if want.startswith(lines[i]) for m in range(1, 5) if " ".join(lines[i:i + m]) == want), None)
        if hit:
            at = sum(hit)
            found.append((at - 1, k, said))
    ends = lambda k: k == kind or k[0] == kind[0] == "H" and k[1:].isdigit() and k < kind  # an <h2> ends the part an <h3> began  # noqa: E731
    return [(i, next((j for j, k2, _ in found[n + 1:] if ends(k2)), len(lines)), said) for n, (i, k, said) in enumerate(found) if k == kind]


def section_of(line: str, text: str, heads: list, task: str, params: dict[str, str], acting: set[str]) -> list[str] | None:
    """The part of the page the answer's line stands in, when its heading says something the task asks for and nothing else in
    the route goes by: the "2027" over one of a dozen tables that each have a row "Summer bank holiday". [kind, heading]."""
    loose = {n: v for n, v in params.items() if n not in acting and not value_in(line, {n: v})}
    said = templatize(re.sub(r"https?://\S+", " ", task), params)
    numbers = {x for x in re.findall(r"(?<![\w.,-])\d+(?![\w,-]|\.\d)", _PLACE.sub(" ", said)) if whole_at(x, line) < 0 and not any(
        whole_at(x, str(v)) >= 0 for v in params.values())}
    lines, best = [_low(x) for x in _lines(text)], None
    for kind in dict.fromkeys(k for k, _ in heads):
        parts = _parts(text, heads, kind)
        if len({_low(x) for _, _, x in parts}) < 2:
            continue
        for a, b, head in parts:
            if _low(line) in lines[a + 1:b] and [_low(x) for _, _, x in parts].count(_low(head)) == 1 and (
                    value_in(head, loose) or any(whole_at(x, head) >= 0 for x in numbers) and
                    any(_mask(x) == _mask(head) and _low(x) != _low(head) for _, _, x in parts)) and (best is None or b - a < best[0]):
                best = (b - a, [kind, templatize(head, params)])
    return best and best[1]


def own_part(spec: dict[str, Any], line: str, text: str, heads: list, params: dict[str, str]) -> list[str] | None:
    """The part the answer's line stands in, when several parts have a line like it and this one has it once: the "Off Peak: £4.00"
    under "Fares", not one of those under "Alternative fares". The heading must be the page's own words. [kind, heading]."""
    alike = lambda part: (every := [], read_answer({**spec, "fresh": False}, part, params, every_one=every))[0]  # noqa: E731
    if spec.get("kind") != "pattern" or len({_low(x) for x in alike(text)}) < 2:
        return None
    lines = _lines(text)
    for kind in sorted({k for k, _ in heads if k[0] == "H"}, reverse=True):  # the closest heading first
        parts = _parts(text, heads, kind)
        for a, b, head in parts:
            if _low(line) in [_low(x) for x in lines[a + 1:b]] and len(alike("\n".join(lines[a + 1:b]))) == 1:
                plain = not re.search(r"\d", head) and re.search(r"[^\W\d_]{3}", head) and not value_in(head, params)
                return [kind, head] if plain and [_low(x) for _, x in heads].count(_low(head)) == 1 and any(alike("\n".join(lines[c + 1:d])) for c, d, _ in parts if c != a) else None
    return None


def in_section(section: list[str], text: str, heads: list, values: dict[str, str]) -> str | None:
    """The text of that part of the page, or None when the page has no such part, or two."""
    got = [(a, b) for a, b, head in _parts(text, heads, section[0]) if _low(head) == _low(fill_in(section[1], values))]
    return "\n".join(_lines(text)[got[0][0] + 1:got[0][1]]) if len(got) == 1 else None


def said_in_heads(spec: dict[str, Any], heads: list, kind: str, values: dict[str, str]) -> list[str]:
    """What stands where the answer did in each heading of one kind. Before the thing's own name other words may stand
    ("Gustav Holst (1874-1934)", "Jean Sibelius (1865-1957)")."""
    every: list[str] = []
    lines, pre = [x for k, x in heads if k == kind], spec["pre"]
    if m := re.match(r"((?:[^\W\d_][^\W\d_.'\u2019-]*\.? ){1,3})(\{(\w+)\})", pre):
        name = _low(values.get(m[3]))
        lines = [x[at.start():] if (at := re.search(r"(?<!\w)" + re.escape(name), _low(x))) and len(_low(x)) == len(x) and not re.search(r"\d", x[:at.start()]) else x for x in lines]
        pre = pre[m.end(1):]
    read_answer({**spec, "pre": pre, "fresh": False}, "\n".join(lines), values, every_one=every)
    return every


def inline_fact(spec: dict[str, Any], task: str, params: dict[str, str]) -> list[str] | None:
    """The label right before a number in a longer line, and its unit, when the task asks for just that ("Calories:586cal
    (29%)Carbohydrates:9g"). The facts around it differ from page to page."""
    label = re.search(_FACT_START + r"([^\W\d_]+(?: [^\W\d_]+){0,2}):\s*$", spec.get("pre") or "")
    number = re.fullmatch(r"\d[\d.,]*\s*([^\W\d_]{0,6}|%)", spec.get("answer") or "")
    return [label.group(1), number.group(1)] if label and number and names_it(label.group(1), task, params) else None


def counted_fact(spec: dict[str, Any], task: str, text: str) -> list[str] | None:
    """What a line that begins with a number counts, when the task asks for just that ("72,031 words (4 hours 22 minutes) with a
    reading ease of ..." for "how many words"), whether the answer has the word in it, and what comes right after it. The rest differs from page to page."""
    if spec.get("pre"):
        return None
    m = re.match(r"(\d[\d.,]*) ([^\W\d_]{3,20})(?![^\W_])", str(spec.get("answer") or "") + str(spec.get("post") or ""))
    if not m or spec["answer"] not in (m[1], m[0]) or not re.search(rf"(?<![^\W_]){re.escape(m[2].lower().removesuffix('s'))}s?(?![^\W_])", _low(task)):
        return None
    after = re.match(r"\s*([^\W\d_]+|\S|$)", (str(spec["answer"]) + str(spec.get("post") or ""))[m.end():])[1]
    return [m[2], m[0] if spec["answer"] == m[0] else "", after] if len(_counted(m[2], after, _lines(text))) == 1 else None


def _counted(word: str, after: str, lines: list[str]) -> dict[str, str]:
    """The lines that begin with a number of these and go on in the same way: "12 words of praise" is no "72,031 words (4 hours)"."""
    rx = re.compile(r"(\d[\d.,]*) " + re.escape(word) + r"(?![^\W_])\s*" + (re.escape(after) + (r"(?![^\W_])" if after.isalpha() else "") if after else "$"), re.I)
    return {m[1]: x for x in lines if (m := rx.match(x))}


def read_answer(spec: dict[str, Any], text: str, values: dict[str, str], start_text: str = "",
                every_one: list[str] | None = None) -> tuple[str | None, str]:
    """The answer and its line. ``every_one`` is given what stands in each line of that shape."""
    if not spec:
        return None, ""
    old = {_low(x) for x in _lines(start_text)} if spec.get("fresh") else set()
    lines = [x for x in _lines(text) if _low(x) not in old]
    if spec.get("above") or spec.get("under"):  # the lines right under (or over) the label the task asks for; two that differ say nothing
        every, label = _lines(text), _low(fill_in(spec.get("above") or spec["under"], values))
        lines = [b if spec.get("above") else a for a, b in zip(every, every[1:]) if _low(a if spec.get("above") else b) == label]
        if spec.get("above") and any(_low(x) in old for x in lines):
            return None, ""  # it stood there before anything was looked up
        if len({_low(x) for x in lines}) != 1:
            return None, ""
    if spec.get("kind") == "pattern":
        said = spec.get("said") or ()
        for vary in (False, True):  # the same numbers around it first; then they may differ (a count, a date)
            rx = re.compile("^" + _context_rx(spec["pre"], values, vary=vary, side="pre", said=said) + r"\s*(\S.*?)\s*" +
                            _context_rx(_NOTES.sub("", spec["post"]), values, vary=vary, side="post", said=said) + r"(?:\[\d+\])*$", re.I)
            every = [(m.group(1).strip(), x) for x in lines if (m := rx.match(x)) and m.group(1).strip()]
            if spec.get("aside") and not vary and every and re.search(r"\d", every[0][0]):  # only right under it is it about the same thing
                under = line_under([every[0][1], 1], text, {})
                every = [(v, x) for v, x in every if x != under or re.search(r"\d", v) or not _low(v).startswith(spec["aside"])]
            if every:
                if every_one is not None:
                    every_one += [x for x, _ in every]
                return every[0]
        if got := _another_one(spec, lines, values):
            return got
        if spec.get("inline"):  # one fact in a run of them ("Serving:465gCalories:441cal (22%)Protein:24g"), said once
            rx = re.compile(_FACT_START + re.escape(spec["inline"][0]) + r":\s*(\d[\d.,]*\s*" + re.escape(spec["inline"][1]) + r")(?![a-z\d])")
            got = {m.group(1): line for line in lines for m in rx.finditer(line)}
            if got:
                return next(iter(got.items())) if len(got) == 1 else (None, "")
        if spec.get("counts"):
            got = _counted(spec["counts"][0], spec["counts"][2], lines)
            return next(((n + (" " + spec["counts"][0] if spec["counts"][1] else ""), x) for n, x in got.items()), (None, "")) if len(got) == 1 else (None, "")
        if spec.get("pair"):
            pre = squash(spec["pre"])
            rx = re.compile("^" + _context_rx(pre, values, vary=False, side="pre") + r"\s*([^\n" + re.escape(pre[-1] + _PAIRS[pre[-1]]) + r"]{1,200}?)\s*" + re.escape(_PAIRS[pre[-1]]), re.I)
            got = {m.group(1): line for line in lines if (m := rx.match(line))}
            return next(iter(got.items())) if len(got) == 1 else (None, "")
        if spec.get("note"):  # "Moons: 274 (Titan, Rhea)" learned, "Moons: 14 (Triton)" here
            rx = re.compile("^" + _context_rx(spec["pre"], values, vary=False, side="pre") + r"\s*(\d[\d.,]*)\s*\([^()]*\)$", re.I)
            got = {m.group(1): line for line in lines if (m := rx.match(line))}
            return next(iter(got.items())) if len(got) == 1 else (None, "")
        return _but_one_name(spec, lines, values)
    want = _low(fill_in(spec.get("line") or "", values))
    for line in lines:
        if want and _low(line) == want:
            return fill_in(spec.get("answer") or line, values), line
    return None, ""


def expected_line(expect: str, example: str, before: str, after: str) -> tuple[str, str] | None:
    """Read the answer where the model said it would appear: "Cart total: {answer}" -> (answer, the line).

    The model wrote this before seeing the page, so it counts only when it is beyond doubt: some words beside the gap, a
    whole line (or the label on one line and the value on the next), not on the page before the steps, one reading only,
    and a number where the example has a number.
    """
    pre, gap, post = squash(expect).partition("{answer}")
    if not gap or "{answer}" in post or len(re.findall(r"[^\W\d_]", pre + post)) < 3:
        return None
    old_lines, lines = _lines(before), _lines(after)
    old, has_digit = {_low(x) for x in old_lines}, bool(re.search(r"\d", example))
    if not has_digit and (not pre.strip() and post.strip()[:1].isalpha() or ":" not in pre and _low(pre + post).strip() in (_low(x).rstrip(": ") for x in lines)):
        return None  # "{answer} Editor" is not "First Assistant Editor"

    def fits(v: str) -> bool:
        return bool(re.search(r"\w", v)) and len(v) <= 120 and (not has_digit or bool(re.search(r"\d", v)))
    ctx = lambda t: r"\s*".join(re.escape(w) for w in t.split())  # noqa: E731
    rx = re.compile("^" + ctx(pre) + r"\s*(.+?)\s*" + ctx(post) + "$", re.I)
    found = {}
    for x in lines:
        m = rx.match(x)
        if m and _low(x) not in old and fits(m.group(1)):
            found[_low(m.group(1))] = (m.group(1), x)
    if not found and not post.strip() and has_digit:
        label = _low(pre).rstrip(": ")
        pairs = lambda xs: [(_low(a).rstrip(": "), b) for a, b in zip(xs, xs[1:])]  # noqa: E731
        seen = {(a, _low(b)) for a, b in pairs(old_lines)}
        for a, b in pairs(lines):
            if a == label and (a, _low(b)) not in seen and re.fullmatch(r"[^\w\s]{0,2}\s?\d[\d.,]*\s?[^\w\s]?", b):
                found[_low(b)] = (b, b)
    return next(iter(found.values())) if len(found) == 1 else None


def route_skill(*, site: str, start_url: str, task: str, params: dict[str, str], steps: list[dict],
                answer_spec: dict[str, Any], secret_params: set[str]) -> dict[str, Any]:
    limits = {n for p in answer_spec.get("pick") or [] for n in params if "{" + n + "}" == p["value"]}
    summary = _short_gaps(templatize(squash(task), params), params, limits)
    # "On https://github.com/vuejs/core/releases ...": the address says which project, so another one's fits this route too
    start = templatize(start_url, params, url=True)
    if "{" in start and re.sub(r"\{(\w+)\}", lambda m: str(params.get(m[1], m[0])), start) == _once(start_url):
        summary = _URL_IN_TEXT.sub(lambda m: start + m[0][len(start_url):] if m[0].startswith(start_url) and not re.search(r"\w", m[0][len(start_url):]) else m[0], summary)
    if exact := forms_of(params):
        rx = re.compile("|".join(map(re.escape, exact)))
        keep = lambda x: rx.sub(lambda m: exact[m[0]], x) if isinstance(x, str) else [keep(v) for v in x] if isinstance(x, list) else {k: keep(v) for k, v in x.items()} if isinstance(x, dict) else x  # noqa: E731
        start, answer_spec = keep(start), keep(answer_spec)
        steps = [{**keep(s), **({"value": s["value"]} if s.get("calendar") else {})} for s in steps]
    body = json.dumps([site, start, summary, steps], sort_keys=True)
    return {
        "skill_id": "act_" + hashlib.sha256(body.encode()).hexdigest()[:16],
        "site": site,
        "start_url": start,
        "summary": summary,
        "params": sorted(params),
        "secret_params": sorted(secret_params),
        "steps": steps,
        "answer": answer_spec,
        "numbers": sorted(n for n, v in params.items() if n not in secret_params and re.fullmatch(r"\d[\d.,]*", str(v))),
    }


def typed_gaps(value: str, params: dict[str, str]) -> str:
    """``templatize`` for what is typed: numbers of one or two digits too ("84, 126"), where each stands once."""
    out = templatize(value, params)
    for name, v in params.items():
        rx = re.compile(r"(\{[^{}]*\})|(?<![\w.,])" + re.escape(str(v)) + r"(?![\w%]|[.,]\d)")
        if re.fullmatch(r"\d{1,2}", str(v)) and "{" + name + "}" not in out and sum(1 for m in rx.finditer(out) if not m.group(1)) == 1:
            out = rx.sub(lambda m: m.group(1) or "{" + name + "}", out)  # noqa: B023
    return out


_SMALL = frozenset("am an as at be by do go he hi if in is it me my no of oh ok on or so to up us we de la le et en un el du es".split())


def _short_gaps(summary: str, params: dict[str, str], limits: set[str] | frozenset = frozenset()) -> str:
    """A value of one or two characters ("page 3") becomes a gap where the task has it exactly once, outside addresses.

    Two letters that are no small word ("jq") mean the same thing each time. ``limits``: the ones that may be amounts ("under $5")."""
    for name, value in params.items():
        v = str(value)
        if not 0 < len(v) < 3 or "{" + name + "}" in summary:
            continue
        rx = re.compile(r"(\{[^{}]*\}|" + _URL_IN_TEXT.pattern + r")|" + (r"(?<![\w.,-])" if name in limits else r"(?<![\w.,$£€-])") + re.escape(v) + r"(?!\w|[.,]\d)")
        times = sum(1 for m in rx.finditer(summary) if not m.group(1))
        if times == 1 or times and re.fullmatch(r"[^\W_]*[^\W\d_][^\W_]*", v) and len(v) == 2 and v.lower() not in _SMALL:
            summary = rx.sub(lambda m: m.group(1) or "{" + name + "}", summary)
    return summary


def template_regex(summary: str, numbers: list[str] | tuple = ()) -> re.Pattern | None:
    """A saved task with its parameters as gaps, so a same-shaped task maps to it with no model call. ``numbers``: the gaps
    that stand for one: "{holiday} {year}" has nothing else between its two to say where one ends."""
    parts = re.split(r"(\{[A-Za-z_][A-Za-z0-9_]{0,39}\})", summary)
    if len(parts) < 3:
        return None
    rx = ""
    seen: set[str] = set()
    for i, p in enumerate(parts):
        m = re.fullmatch(r"\{([A-Za-z_][A-Za-z0-9_]{0,39})\}", p)
        if m:
            name = m.group(1)
            beside = any(0 < j < len(parts) - 1 and parts[j].isspace() for j in (i - 1, i + 1))
            rx += f"(?P={name})" if name in seen else f"(?P<{name}>" + (r"\d[\d.,]*" if beside and name in numbers else ".+?") + ")"
            seen.add(name)
        else:
            rx += re.escape(re.sub(r"\s+", " ", p).casefold())  # keep the spaces at its edges
    try:
        return re.compile("^" + rx + "$")
    except re.error:
        return None


_ASKS = re.compile(r"\b(?:tell me|report|give me|show me|let me know|say|find out|note(?: down)?|read(?: off| out)?|what(?: is|'s)|get me)\b")
_ITS_PAGE = re.compile(
    r"\s+(?:(?:that |which )?(?:it|its page|the page|the (?:article|table|infobox)) (?:gives|shows|lists|says|has|uses|names|belongs to|is (?:in|from|listed (?:in|under)))"
    r"|(?:listed|shown|given|stated|there|(?:listed |shown |given )?(?:on|in) (?:its|the|this|that) (?:page|profile|table|infobox|article|summary|list|box|entry)))(?: there| here| for it)?$")


def other_question(summary: str, low_task: str) -> tuple[re.Match, list[str]] | None:
    """Does the task go the way of the saved one but ask for something else at its end ("... and tell me its rocket capacity",
    saved for "its stack size")? Gives the match, for its values, and what the page may call the fact, the likeliest name first."""
    parts = re.split(r"(\{[A-Za-z_][A-Za-z0-9_]{0,39}\})", re.sub(r"\s+", " ", summary))
    for k in range(len(parts) - 1, -1, -2):
        piece = parts[k].casefold()
        ask = max(_ASKS.finditer(piece), key=lambda m: m.end(), default=None)
        if not ask:
            continue
        old, seen = piece[ask.end():].strip(), set()
        over = ""  # "the price of the {item}": what leads over to the value stays
        if k < len(parts) - 1:
            old, over = " ".join(old.split()[:-2]), " ".join(["", *old.split()[-2:], ""])
            if not old:
                return None
        rx = ""
        for i, p in enumerate(parts):
            if i % 2:
                rx += f"(?P={p[1:-1]})" if p in seen else f"(?P<{p[1:-1]}>.+?)"
                seen.add(p)
            else:
                rx += re.escape(p.casefold()) if i != k else re.escape(piece[:ask.end()]) + r" (?P<q__>.{2,80}?)" + re.escape(over)
        try:
            m = re.match("^" + rx + r"[.?!]?$", low_task)
        except re.error:
            return None
        new = m["q__"].strip() if m else ""
        if not new or new == old or any(re.search(r"[,;:]|\b(?:and|then|or)\b", x) or len(x.split()) > 9 for x in (old, new)):
            return None
        fact = re.sub(r"^(?:(?:the|its|their|his|her|a|an|what|which) )+", "", _ITS_PAGE.sub("", new))
        names = [fact, *(re.sub(r"^(?:name|number|amount) of (?:the |its )?", "", fact),)]
        return m, [x for x in dict.fromkeys(names) if re.search(r"[^\W\d_]{2}", x) and len(x) <= 40]
    return None


def site_of(url: str) -> str:
    host = urlsplit(url or "").hostname or ""
    port = urlsplit(url or "").port
    base = registrable(host) or host
    return f"{base}:{port}" if host in ("localhost", "127.0.0.1") and port else base


def spans_for(task: str, params: dict[str, str]) -> dict[str, list[int]] | None:
    """Where each parameter sits in the task, so an exact repeat gets its values from the task, not from storage."""
    out = {}
    for name, value in params.items():
        i = task.find(str(value))
        if i < 0:
            return None
        out[name] = [i, i + len(str(value))]
    return out


def challenge_on(text: str) -> bool:
    return bool(_CHALLENGE.search((text or "")[:3000]))


# Whole pages that only say no. They are a few lines long and have nothing to act on.
_TURNED_AWAY = re.compile(r"you don['\u2019]t have permission to access|you do not have permission to access|\byou have been blocked\b|\byour (?:request|access|ip(?: address)?) (?:has been|was|is) (?:blocked|denied)|"
                          r"\brequest (?:was )?blocked\b|^\W*(?:error )?(?:access (?:is )?denied|403 forbidden|403\b.{0,20}forbidden|forbidden)\W*$", re.I | re.M)


def turned_away(obs: dict[str, Any], status: int = 200) -> str:
    """Why this page is not the site's own: a human check, the site refusing the browser, or the site being out of order.
    ``status``: what the site answered with. "" when it is."""
    text, els = obs.get("text") or "", obs.get("els") or []
    if str(obs.get("url") or "").startswith("chrome-error:"):
        return "the page could not be opened: the site is down, or refuses this browser. Use another source"
    if challenge_on(text) and len(els) < 25:
        return "the site shows a human check; Compass does not get past those"
    if re.search(r"^access is temporarily restricted$", text, re.I | re.M):  # inside a page that is there otherwise
        return "the site does not serve this browser here (it says: Access is temporarily restricted). Use another source"
    if len(text) < 1200 and len(els) < 8 and _TURNED_AWAY.search(text):
        return "the site refuses this browser (it says: " + next((x.strip() for x in text.split("\n") if _TURNED_AWAY.search(x)), "no access")[:120] + "). Use another source"
    if status == 403 and not text.strip() and not els:
        return "the site refuses this browser (HTTP 403 with an empty page). Use another source"
    if status >= 429 and len(text) < 1500 and len(els) < 12:  # little more than the message: nothing to go on with
        if status == 429 or re.search(r"\brate.limit|too many requests", text, re.I):
            return "the site takes no more requests from here for now (too many in a short time). Wait some minutes, or use another source"
        if status >= 500:
            return f"the site is out of order at the moment (it answered with error {status}). Try again later, or use another source"
    return ""


def not_opened(exc: BaseException) -> str:
    """Why an address could not be opened, for someone who does not know the browser's codes."""
    msg = str(exc)
    if m := re.search(r"Timeout \d+ms", msg):
        return f"the page did not finish loading in time ({m[0]}). Try again later, or check the address"
    if "Cannot navigate to invalid URL" in msg or "ERR_INVALID_URL" in msg:
        return "that is not a valid address; give a full http:// or https:// address"
    code = re.search(r"net::(ERR_\w+)", msg)
    if not code:
        return msg.split("\nCall log:", 1)[0][:300]
    if code[1] in ("ERR_NAME_NOT_RESOLVED", "ERR_ADDRESS_UNREACHABLE", "ERR_INTERNET_DISCONNECTED"):
        return f"there is no site at that address, or no internet connection ({code[1]})"
    if code[1].startswith("ERR_CERT"):
        return f"the site's certificate is not valid, so it was not opened ({code[1]})"
    return f"the site closed the connection: it is down, or refuses this browser ({code[1]}). Use another source"


def is_external(exc: BaseException) -> bool:
    msg = str(exc).lower()
    return any(k in msg for k in ("does not resolve", "err_name_not_resolved", "err_connection", "net::", "timeout 25000ms",
                                   "status 5", "is not a public address"))


__all__ = [
    "ACT_VERBS", "NeedsApproval", "NeedsConfirm", "Tab", "Trace", "acting_params", "check_after", "classify_failure", "expected_line", "fill_in",
    "make_answer_spec", "not_opened", "open_fields", "open_words",
    "read_answer", "render_observation", "route_skill", "run_step", "site_of", "spans_for", "template_regex", "templatize",
]
