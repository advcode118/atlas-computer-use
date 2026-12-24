"""Picks a day in a calendar that opens on the page, by reading which months it shows and turning its pages.

A calendar is found by its days: 28 or more small cells that count up from 1. The month is what a cell says of its own date,
or the nearest month and year written above. Nothing is clicked but the calendar's own arrows, its month and year lists,
and the one day."""
from __future__ import annotations

import time
from datetime import date
from typing import Any, Callable

from compass.actions import _PRELUDE
from compass.fields import when

TURNS = 40  # pages of a calendar to turn before giving up

# ([y, m, d], mark) -> {months, day, off, go, lists}: the months shown as [year, month], and the marked thing to click next.
_DATES_JS = r"""
  const langs = [...new Set([document.documentElement.lang || 'en', 'en'])]; const names = new Map();
  for (const l of langs) for (const month of ['long', 'short']) for (let i = 0; i < 12; i++) {
    let n = ''; try { n = new Intl.DateTimeFormat(l, {month}).format(new Date(2026, i, 15)); } catch (err) { continue; }
    n = low(n).replace(/\./g, ''); if (n.length > 1 && !names.has(n)) names.set(n, i + 1); }
  const word = [...names.keys()].sort((a, b) => b.length - a.length).map(n => n.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|');
  const inWords = new RegExp('(?<![\\p{L}\\d])(' + word + ')\\.?(?![\\p{L}])', 'u');
  const dateOf = t => { t = low(t); let k = /(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)/.exec(t); if (k) return [+k[1], +k[2], +k[3]];
    k = inWords.exec(t); if (!k) return null; const yr = /(?<!\d)(\d{4})(?!\d)/.exec(t), dd = /(?<!\d)(\d{1,2})(?:st|nd|rd|th|\.)?(?!\d)/.exec(t);
    return yr && dd ? [+yr[1], names.get(k[1]), +dd[1]] : null; };
  const own = e => { for (const x of [e, ...e.querySelectorAll('*')]) for (const a of ['data-date', 'data-day', 'datetime', 'aria-label', 'title', 'data-iso', 'data-value']) {
    const got = x.getAttribute(a) && dateOf(x.getAttribute(a)); if (got) return got; } return null; };
"""
CALENDAR_JS = "([y, m, d, last, el]) => {" + _PRELUDE + "return (() => {" + _DATES_JS + r"""
  document.querySelectorAll('[data-compass-day]').forEach(e => e.removeAttribute('data-compass-day'));
  const num = e => { const k = /^(\d{1,2})(?![\d:.,\/-])/.exec(norm(e.innerText || '')); return k && e.innerText.length <= 24 && +k[1] > 0 && +k[1] < 32 &&
    !e.innerText.trim().split(/\s*[\n\t]\s*/).slice(1).some(x => /^\d{1,2}$/.test(x)) ? +k[1] : 0; };  // a day, with its price maybe; not a week
  const small = [...every('td,button,a,span,div,li,abbr,[role=gridcell]')].filter(e => (e.innerText || '').length <= 24 && num(e) && vis(e) &&
    !e.closest('th') && !/week-?(?:num|no)/i.test(e.getAttribute('class') || ''));
  const set = new Set(small); const cells = small.filter(e => !set.has(e.parentElement));
  const runs = []; let run = [];  // the days of one month: those of other months may stand before and after
  const full = () => { if (run.length >= 28) runs.push(run); };
  for (const c of cells) { const n = num(c); if (n === run.length + 1) run.push(c); else { full(); run = n === 1 ? [c] : []; } }
  full();
  if (!y && last !== 'at') { runs.forEach(r => r[0].setAttribute('data-compass-was', '1')); return runs.length; }  // those that stand on the page anyway
  const fresh = runs.filter(r => !r[0].hasAttribute('data-compass-was')); if (fresh.length && y) runs.splice(0, runs.length, ...fresh);
  else if (y) for (let box = document.querySelector('[data-compass-box]'); box && runs.length > 1; box = above(box)) {  // none opened: the nearest one
    const near = runs.filter(r => box.contains(r[0])); if (near.length) { runs.splice(0, runs.length, ...near); break; } }
  if (!runs.length) return {months: []};
  const after = (a, b) => !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
  const label = every('*').filter(e => (e.innerText || '').length <= 40 && !['OPTION', 'SELECT', 'SCRIPT', 'STYLE'].includes(e.tagName) && (e.innerText || '').trim() && vis(e));
  const picks = every('select').filter(vis);
  const lists = {m: picks.find(s => s.options.length >= 12 && s.options.length <= 13 && [...s.options].filter(o => inWords.test(low(o.text))).length >= 12),
    y: picks.find(s => s.options.length > 1 && [...s.options].filter(o => /^\s*\d{4}\s*$/.test(o.text)).length === s.options.length)};
  const turns = e => { const b = e.closest('a,button,[role=button]') || e.querySelector('a,button,[role=button]');  // "Jan" on the way to the next month
    return !!b && /\b(?:next|prev|previous)\b/.test(low([b.title, b.getAttribute('aria-label'), b.getAttribute('class'), b.getAttribute('rel')].join(' '))); };
  const shown = s => s && s.selectedOptions[0] ? s.selectedOptions[0].text : '';
  const monthOf = (r, prev) => { const says = own(r[0]) || own(r[14]); if (says) return says.slice(0, 2);
    let mm = 0, yy = 0; const before = label.filter(e => after(e, r[0]) && !e.contains(r[0]) && (!prev || after(prev, e)));
    for (const e of before.reverse()) { const t = low(e.innerText), k = inWords.exec(t), n = /(?<!\d)((?:19|20)\d{2})(?!\d)/.exec(t);
      if (k && !mm && (n || !turns(e)) && t.replace(/[\d\s,.]/g, '').length <= k[1].length + 6) { mm = names.get(k[1]); if (n) { yy = +n[1]; break; } } else if (n && !yy && t.replace(/\D/g, '').length === 4) yy = +n[1];
      if (mm && yy) break; }
    if (!mm && lists.m) { const k = inWords.exec(low(shown(lists.m))); mm = k ? names.get(k[1]) : 0; }
    if (!yy && lists.y) yy = +shown(lists.y) || 0;
    return [yy, mm]; };
  if (last === 'at') { const months = runs.map((r, n) => monthOf(r, n ? runs[n - 1][27] : null));  // what was clicked: a day, or something else of the calendar
    for (let n = 0; n < runs.length; n++) { const i = runs[n].findIndex(x => x.contains(el) || el.contains(x)); if (i >= 0) return months[n][0] && months[n][1] ? {day: [...months[n], i + 1], alone: runs.length === 1} : {}; }
    for (let box = runs[0] && runs[0][0], k = 0; box && k < 9 && (box.innerText || '').length < runs.length * 400; k++, box = above(box)) if (box.contains(el)) return {turn: true};
    return {}; }
  const months = runs.map((r, n) => monthOf(r, n ? runs[n - 1][27] : null));
  if (months.some(([a, b]) => a && b)) for (let n = runs.length - 1; n >= 0; n--) if (!months[n][0] || !months[n][1]) { if (!last) return {months, moving: true}; runs.splice(n, 1); months.splice(n, 1); }
  const out = {months, lists: !!(lists.m && lists.y)};
  if (months.some(([a, b]) => !a || !b)) return out;
  const at = months.findIndex(([a, b]) => a === y && b === m);
  if (at >= 0) { const cell = runs[at][d - 1]; if (!cell) return out; const says = own(cell);
    if (says && says.join() !== [y, m, d].join()) return out;
    const parts = [cell, ...cell.querySelectorAll('button,a,[role=button]')];
    out.off = parts.some(e => e.disabled || e.getAttribute('aria-disabled') === 'true' || /(^|[\s_-])(disabled|unavailable|blocked|sold-?out|inactive)($|[\s_-])/i.test(e.getAttribute('class') || ''));
    (parts.length === 2 ? parts[1] : cell).setAttribute('data-compass-day', 'day'); out.day = true; return out; }
  if (lists.m && lists.y) { lists.m.setAttribute('data-compass-day', 'month'); lists.y.setAttribute('data-compass-day', 'year');
    out.month = [...lists.m.options].filter(o => inWords.test(low(o.text)) && names.get(inWords.exec(low(o.text))[1]) === m).map(o => o.index)[0];
    out.year = [...lists.y.options].filter(o => +o.text === y).map(o => o.index)[0];
    if (out.month !== undefined && out.year !== undefined) return out; }
  const key = ([a, b]) => a * 12 + b; const on = key([y, m]) > Math.max(...months.map(key));
  const says = e => low([e.getAttribute('aria-label'), e.getAttribute('title'), e.getAttribute('class'), e.getAttribute('data-handler'), e.innerText, ...[...e.querySelectorAll('svg,i,span')].map(x => x.getAttribute('class') + ' ' + (x.getAttribute('data-icon') || '') + ' ' + (x.getAttribute('aria-label') || ''))].join(' '));
  const ahead = /next|forward|later|right|\u203a|\u2192|\u276f|(^|\s)>(\s|$)|\u25b6|\u25ba/, back = /prev|back|earlier|left|\u2039|\u2190|\u276e|(^|\s)<(\s|$)|\u25c0|\u25c4/;
  const press = listed().filter(e => vis(e) && !cells.some(c => c.contains(e) || e.contains(c)) && (e.innerText || '').length < 30);
  const icons = every('i,span,div,svg,th').filter(e => vis(e) && (e.innerText || '').trim().length < 3 && getComputedStyle(e).cursor === 'pointer' && !press.some(p => p === e || p.contains(e)));
  for (let box = runs[0][0], k = 0; box && k < 12; k++, box = above(box)) { if (!box.contains(runs[runs.length - 1][27])) continue;
    const inside = [...press, ...icons].filter(e => box.contains(e) && !/year|decade|slide/.test(says(e)));
    const to = (x, not) => inside.filter(e => x.test(says(e)) && !not.test(says(e)) && !/[\u00ab\u00bb]/.test(says(e)));
    let fit = on ? to(ahead, back) : to(back, ahead); if (!fit.length) fit = inside.filter(e => (on ? /\u00bb/ : /\u00ab/).test(says(e)));  // often a whole year
    if (!fit.length) { const k = (key(months[on ? months.length - 1 : 0]) + (on ? 0 : -2) + 12) % 12 + 1;  // the arrow is called by the month it leads to
      fit = inside.filter(e => { const t = low(e.getAttribute('aria-label') || e.getAttribute('title') || e.innerText), w = inWords.exec(t); return w && t.length <= 24 && names.get(w[1]) === k; }); }
    if (fit.length) { const e = on ? fit[fit.length - 1] : fit[0]; if (e.disabled || e.getAttribute('aria-disabled') === 'true') return {...out, end: true};
      e.setAttribute('data-compass-day', 'go'); out.go = true; return out; } }
  return out; })(); }"""

AT_JS = "el => (" + CALENDAR_JS + ")([0, 0, 0, 'at', el])"  # what a person's click on ``el`` means in a calendar

# A page that shows a whole month with something in each day: the cell of one day, when the days of exactly one month stand there, in
# order, and the page says over them which month of which year that is. With ``answer``: the way to it in that cell. With ``way``: what stands there.
DAY_CELL_JS = "([y, m, d, answer, way, task]) => {" + _PRELUDE + "return (() => {" + _DATES_JS + r"""
  const week = new Map(); for (const l of langs) for (const weekday of ['long', 'short', 'narrow']) for (let i = 0; i < 7; i++) {
    let n = ''; try { n = low(new Intl.DateTimeFormat(l, {weekday}).format(new Date(2026, 1, 1 + i))).replace(/\./g, ''); } catch (err) { continue; }
    for (const w of new Set([n, n.slice(0, 2)])) week.set(w, (week.get(w) || new Set()).add(i)); }
  // 15 for "15", "Mar 15" and "Mon, 15 March"; -1 for a day of another month
  const dayOf = e => { if ((e.textContent || '').length > 600) return 0; const line = low((e.innerText || '').trim().split('\n')[0]).split('\t')[0]; let day = 0, other = false;
    for (const w of line.split(/[\s,.]+/).filter(w => /[\p{L}\p{N}]/u.test(w))) { const n = /^(\d{1,2})(?:st|nd|rd|th)?$/.exec(w); if (n) { if (day) return 0; day = +n[1]; }
      else if (names.has(w)) other = names.get(w) !== m; else if (!week.has(w) || w.length < 2) return 0; }
    return day < 1 || day > 31 ? 0 : other ? -1 : day; };
  const boxes = new Map(); for (const e of every('td,[role=gridcell],li,div')) { const n = dayOf(e); if (!n || !vis(e)) continue;
    const box = e.matches('td,[role=gridcell]') ? e.closest('table,[role=grid]') : above(e); if (box) boxes.set(box, [...(boxes.get(box) || []), [n, e]]); }
  const runs = []; for (const kin of boxes.values()) { let run = []; const full = () => { if (run.length >= 28) runs.push(run); };
    for (const [n, e] of kin) if (n === run.length + 1) run.push(e); else { full(); run = n === 1 ? [e] : []; } full(); }
  if (runs.length !== 1 || runs[0].length !== new Date(y, m, 0).getDate()) return null;
  const run = runs[0], cell = run[d - 1], says = own(cell); if (!cell || says && says.join() !== [y, m, d].join()) return null;
  const tr = cell.closest('tr'), at = tr ? [...tr.cells].indexOf(cell) : -1, head = tr && [...tr.closest('table').rows].find(r => [...r.cells].filter(c => week.has(low(c.innerText).replace(/\./g, '').slice(0, 99))).length >= 7);
  if (head && at >= 0 && [...tr.cells].every(c => c.colSpan === 1) && head.cells.length === tr.cells.length) {
    const t = low(head.cells[at].innerText); if (!(week.get(t) || new Set()).has(new Date(y, m - 1, d).getDay())) return null; }
  let over = ''; {  // the nearest month with its year above the days, that is no link to another one
    const link = 'a,button,[role=button],select,option,script,style,noscript,textarea';
    const bare = e => { const out = [], walk = document.createTreeWalker(e, NodeFilter.SHOW_TEXT); for (let n = walk.nextNode(); n; n = walk.nextNode()) if (!n.parentElement.closest(link)) out.push(n.data); return low(out.join(' ')); };
    const both = new RegExp('(?<![\\p{L}\\d])(' + word + ')\\.?,? ((?:19|20)\\d{2})(?!\\d)|(?<!\\d)((?:19|20)\\d{2}),? (' + word + ')(?![\\p{L}])', 'gu');
    const above_ = every('*').filter(e => (e.textContent || '').length <= 160 && !e.closest(link) && !e.contains(run[0]) && (e.compareDocumentPosition(run[0]) & Node.DOCUMENT_POSITION_FOLLOWING) && vis(e));
    let said = null; for (const e of above_.reverse()) { const got = [...bare(e).matchAll(both)].map(k => [+(k[2] || k[3]), names.get(k[1] || k[4])].join()); if (got.length) { said = new Set(got); over = norm(e.innerText); break; } }
    if (!said || said.size !== 1 || !said.has([y, m].join())) { if (!says) return null; over = ''; } }
  const text = e => norm(e.innerText), line = low(text(cell)).length <= 200 ? text(cell) : text(cell).slice(0, 200);
  // what says which of the things in a cell this is: a class of the page's that the task names ("sunrise"), or that it is the only one
  const stem = w => low(w).slice(0, 5), named = c => (c.match(/[a-z]{4,}/gi) || []).some(w => (task.match(/\p{L}{4,}/gu) || []).some(x => stem(x) === stem(w)));
  const by = e => [over, ...[e, cell].flatMap(x => [x.title, x.getAttribute('aria-label')])].filter(Boolean).map(norm).join('\n');  // what stands over the days and is said of this one
  const alone = e => { const t = low(text(e)), all = low(text(cell)); return !!t && all.endsWith(t) && !!dayOf({textContent: all, innerText: all.slice(0, -t.length)}); };
  if (!way) { const want = low(answer), hits = [...cell.querySelectorAll('*')].filter(e => vis(e) && low(text(e)) === want), leaf = hits.filter(e => !hits.some(x => x !== e && e.contains(x)));
    if (!want || leaf.length !== 1) return null; const e = leaf[0];
    for (const c of [...e.classList].filter(c => !/\d/.test(c) && named(c))) { const sel = e.tagName.toLowerCase() + '.' + CSS.escape(c); if (cell.querySelectorAll(sel).length === 1) return {sel, over: by(e)}; }
    return alone(e) ? {sel: e.tagName.toLowerCase(), only: true, over: by(e)} : null; }
  const f = [...cell.querySelectorAll(way.sel)].filter(e => vis(e) && (!way.only || alone(e)));
  return f.length === 1 && text(f[0]) ? {value: text(f[0]), line, over: by(f[0])} : null; })(); }"""

# Has a click on a day been taken? How the marked cell looks beside the other days, whether it says that it is chosen, and which
# boxes of the page hold that day.
DAY_TAKEN_JS = "([y, m, d]) => {" + _PRELUDE + "return (() => {" + _DATES_JS + r"""
  const e = document.querySelector('[data-compass-day="day"]'); if (!e) return null; if (document.activeElement && e.contains(document.activeElement)) document.activeElement.blur();
  const look = e => [e, ...e.querySelectorAll('*')].slice(0, 6).map(x => { const s = getComputedStyle(x); return [x.tagName, x.className, x.getAttribute('aria-selected'), x.getAttribute('aria-pressed'), x.getAttribute('aria-current'),
    s.backgroundColor, s.color, s.fontWeight, s.borderColor, s.boxShadow].join('|'); }).join(' / ');
  const cell = e.closest('td,[role=gridcell]') || e, box = cell.closest('table,[role=grid]') || above(cell), all = [...box.querySelectorAll(cell.tagName)].filter(x => vis(x) && /^\d{1,2}$/.test(norm(x.innerText)));
  const mine = look(cell), unlike = all.filter(x => look(x) === mine).length === 1, says = [cell, ...cell.querySelectorAll('*')].some(x => ['aria-selected', 'aria-pressed', 'aria-checked'].some(a => x.getAttribute(a) === 'true')
    || unlike && /select|chosen|picked/i.test(x.getAttribute('class') || ''));
  const holds = [...every('input')].filter(x => (x.value || '').length < 40 && (dateOf(x.value) || []).join() === [y, m, d].join()).map(x => x.name || x.id);
  return {look: mine, unlike, says, holds, page: performance.timeOrigin}; })(); }"""


def taken(frame: Any, day: date) -> dict | None:
    """How the page shows ``day`` in the one calendar that stands on it, now. None when it cannot be seen."""
    try:
        frame.mouse.move(0, 0)  # what the pointer is on looks another way
        if frame.evaluate(CALENDAR_JS, [0, 0, 0, False]) != 1 or not frame.evaluate(CALENDAR_JS, [day.year, day.month, day.day, False]).get("day"):
            return None
        return frame.evaluate(DAY_TAKEN_JS, [day.year, day.month, day.day])
    except Exception:  # noqa: BLE001 - it is going to another page
        return None


def pick_here(frame: Any, day: date, wait: Callable[[int], None]) -> str:
    """Clicks ``day`` in the calendar that stands on the page, which then has to show it as chosen. Returns "" or why it could not."""
    was: list = []
    if why := pick_day(frame, None, day, wait, False, lambda: was.append(taken(frame, day))):
        return why
    before, end = (was or [None])[0] or {}, time.monotonic() + 4.0
    while time.monotonic() < end:
        now = taken(frame, day)
        if now and (now["says"] or now["holds"] or now["unlike"] and (now["look"] != before.get("look") or now["page"] != before.get("page"))):
            return ""
        wait(150)
    return "the calendar does not show that day as chosen"


def with_days(rows: list[dict], params: dict[str, str], stands: bool = True) -> list[dict]:
    """The steps of a first visit, with each day of the task that was clicked in a calendar as one step: that day, for the
    control that opened it. How often its pages were turned was right for this one day only, and "5" is the 5th of whichever month
    shows. A day the task words another way ("from 5 to 9 January") is kept whole. A calendar that stands on the page without
    anything that opens it is used where it stands, if it is the only one and ``stands``."""
    means = {day.isoformat(): said for said in params.values() if (day := when(said))}
    out: list[dict] = []
    for row in rows:
        if not row.get("day"):
            out.append(row)
            continue
        kept = list(out)
        while kept and kept[-1].get("turn"):
            kept.pop()
        opener = kept.pop() if kept else {}
        again = opener.get("calendar")  # the second day of a stay, in the calendar that is still open
        if not again and (opener.get("verb") != "click" or not opener.get("target") or (opener.get("after") or {}).get("url") or opener.get("day")):
            here = stands and row.get("alone") and row["day"] in means and not row.get("commits") and not (row.get("target") or {}).get("frame")
            out = [*kept, *([opener] if opener else []), {**row, "verb": "fill", "target": None, "value": means[row["day"]], "calendar": "here"}] if here else [*out, row]
            continue
        out = [*kept, *([opener] if again else []), {**opener, "verb": "fill", "value": means.get(row["day"], row["day"]), "after": {}, "calendar": "open" if again else "opens"}]
    return out


def pick_day(frame: Any, loc: Any, day: date, wait: Callable[[int], None], opens: bool = True, first: Callable[[], Any] = lambda: None) -> str:
    """Opens the calendar of ``loc``, or takes the one that is open, and clicks ``day`` in it. Returns "" or why it could not."""
    look = lambda last=False: frame.evaluate(CALENDAR_JS, [day.year, day.month, day.day, last])  # noqa: E731
    find = lambda mark: frame.locator(f'[data-compass-day="{mark}"]').first  # noqa: E731
    shown = (opens or loc is None) and frame.evaluate(CALENDAR_JS, [0, 0, 0, False])
    if loc is None and shown != 1:
        return "not one calendar stands on the page"
    loc is None or loc.evaluate("e => { document.querySelectorAll('[data-compass-box]').forEach(x => x.removeAttribute('data-compass-box')); e.setAttribute('data-compass-box', '1'); }")
    if opens and not (shown and loc.get_attribute("aria-expanded", timeout=1000) == "true"):
        loc.click(timeout=5000)
    end = time.monotonic() + (1.0 if shown else 3.0)
    while not look()["months"]:
        if time.monotonic() > end:
            if not shown or loc is None:
                return "no calendar opens there"
            loc.click(timeout=5000)  # it was open, and the click put it away
            shown, end = 0, time.monotonic() + 3.0
        wait(100)
    wait(250)  # it may still be sliding in
    for _ in range(TURNS):
        end = time.monotonic() + 1.5
        while (seen := look()).get("moving") and time.monotonic() < end:
            wait(50)  # two months pass each other
        if seen.get("moving"):
            seen = look(True)
        if seen.get("off"):
            return f"the calendar does not offer {day.isoformat()}"
        if seen.get("day"):
            first()
            find("day").click(timeout=4000)
            wait(200)
            return ""
        if seen.get("month") is not None and seen.get("year") is not None:
            find("year").select_option(index=seen["year"], timeout=3000)
            wait(150)
            if (seen := look()).get("month") is not None:
                find("month").select_option(index=seen["month"], timeout=3000)
        elif seen.get("go"):
            try:
                find("go").click(timeout=1500)
            except Exception:  # noqa: BLE001 - it never stands still, or something hangs over it
                find("go").evaluate("e => e.click()", timeout=1500)
        else:
            return "the calendar ends before that day" if seen.get("end") else "its months cannot be read or turned"
        end = time.monotonic() + 2.0
        while (now := look()) and now.get("months") == seen.get("months") and not now.get("day") and time.monotonic() < end:
            wait(50)
        if now.get("months") == seen.get("months") and not now.get("day"):
            return "the calendar does not turn its page"
    return "that day is too far away to turn to"
