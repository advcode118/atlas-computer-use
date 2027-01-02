"""Answers that are more than one value: a few facts about one thing, or the same facts for each thing in a list.

The model gives them as a small table. Each value must stand on the page, and the values of one row close together. A list
is saved as the block on the page that repeats, with the way from there to each fact. A repeat reads all of a row from one
block, so a title is never put beside another thing's price, and only while the list has the shape it had."""
from __future__ import annotations

import re
from typing import Any, Iterable

from atlas.compass.pageweb import squash
from compass import choose

MOST = 60  # rows in one answer
MOST_READ, MOST_PAGES = 2000, 100  # of a list that is read on by itself
APART = 14  # lines of page text that the values of one thing may span
_NUMBERS = "one two three four five six seven eight nine ten eleven twelve".split()
_PICKS = re.compile(
    r"\b(?:under|over|below|above|less|more|fewer|at least|at most|up to|between|only|except|without|not|which|whose|who|where|"
    r"(?:that|with|in|on|from|by|before|after|since) (?!(?:its|it|them|there|their|this|full|page|order|the (?:first|top|list|page|results?|table|site|prices?|names?))\b)[a-z]+|"
    r"(?!(?:first|latest|newest|interest|request|forest|test|rest|guest|digest|west)\b)\w{3,}est|best|worst|most|least|last|random)\b", re.I)
_MANY = re.compile(rf"\b(?:all|each|every|list|(?:first|top|last|next|latest) (?:\d+|{'|'.join(_NUMBERS[2:])}))\b", re.I)

SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False, "required": ["names", "rows", "more", "want", "pick"],
    "properties": {"names": {"type": "array", "items": {"type": "string"}},
                   "rows": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}},
                   "more": {"type": "string"}, "want": {"type": "integer"}, "pick": choose.SCHEMA},
}
LONG_HELP = (
    "A long list that the task wants without a gap from its first thing on (all of it, or the first 25): write only the first 5 rows and set `more`, and the rest is "
    "read for you. `more`: \"here\" when the page shows the rest, else the exact text or name of the control that leads to the rest (\"Next\", \"Load more\", or \"2\" "
    "when there are only page numbers); \"\" when `rows` has everything, or when the task picks things out of the list by anything but a number. "
    "`want`: with `more`, how many things the task asks for, 0 for all of them. " + choose.HELP)
HELP = (
    "- `table`: instead of `answer`, only when the task asks for more than one value. `names`: what each value of a row is, in a word or two (\"title\", \"price\"). "
    "`rows`: a list has one row for each thing, in page order, all that the task asks for and no others; several facts about one thing are one row. Each value "
    "exactly as the page shows it, \"\" when the thing has none. `evidence` is then \"\" for a list, or for several facts about one thing "
    "the whole line of each, one per line, in the order of `names`. Values noted with keep go in too: a comparison has one row for each thing compared. " + LONG_HELP + """
- `worked`: instead of `answer`, only when the task asks for a difference or a total that no line of the page shows: what comes out, as one number in the unit that the task asks for ("162", "$12.50"). `how`: "total" when they are added up, "difference" when one is taken away from the other. `of`: the values it is made of, each exactly as its page shows it (also those noted with keep), for a difference the one that is taken away last. `evidence`: the whole line of each, one per line, in that order. It is worked out again from them.""")
WORKED: dict[str, Any] = {"worked": {"type": "string"}, "how": {"type": "string", "enum": ["difference", "total"]}, "of": {"type": "array", "items": {"type": "string"}}}


def asked(task: str) -> bool:
    """May the task want a long list? Such a reply takes longer to write."""
    return bool(_MANY.search(re.sub(r"https?://\S+", " ", task)))


def tidy(data: dict[str, Any]) -> dict[str, Any]:
    """The reply with its table checked for form, as ``names`` and ``rows``; a single value is an ordinary answer."""
    if data.get("of"):  # its values are proven and saved like several facts, and the sum of them is the answer
        of = [squash(str(v)) for v in data["of"]]
        return {**data, "answer": squash(str(data["worked"])), "table": {"names": [f"value {i + 1}" for i in range(len(of))], "rows": [of], "how": data["how"]}}
    got = data.get("table") or {}
    rows = [[squash(str(v or "")) for v in row] for row in (got.get("rows") or [])[:MOST] if isinstance(row, (list, tuple))]
    rows = [r for r in rows if any(r)]
    wide = max(map(len, rows), default=0)
    names: list[str] = []
    for i in range(wide):
        name = squash(str((got.get("names") or [])[i] if i < len(got.get("names") or []) else ""))[:40] or "value"
        names.append(name if name not in names else f"{name} {i + 1}")
    rows = [r + [""] * (wide - len(r)) for r in rows]
    data = {k: v for k, v in data.items() if k != "table"}
    if len(rows) == 1 and wide == 1 and not got.get("pick"):
        value, line = rows[0][0], str(data.get("evidence") or "")
        return {**data, "answer": value, "evidence": line if value.lower() in line.lower() else value}
    if rows:
        data["table"] = {"names": names, "rows": rows}
        data["answer"] = in_words(data["table"])
        more, pick = squash(str(got.get("more") or ""))[:80], choose.checked(got.get("pick"), names)
        if more or pick:
            data["table"].update(more=more or "here", want=max(0, int(got.get("want") or 0)), **({"pick": pick} if pick else {}))
    return data


def as_data(table: dict[str, Any]) -> dict[str, str] | list[dict[str, str]]:
    """``{"price": ...}`` for facts about one thing, a list of those for a list."""
    out = [dict(zip(table["names"], r)) for r in table["rows"]]
    return out[0] if len(out) == 1 else out


def in_words(table: dict[str, Any]) -> str:
    """One line for each thing ("Kettle, $31.00"), or for each fact ("price: $31.00")."""
    names, rows = table["names"], table["rows"]
    if len(rows) == 1 == len(names):
        return rows[0][0]
    if len(rows) == 1 and not all(re.fullmatch(r"value(?: \d+)?", n) for n in names):
        return "\n".join(f"{n}: {v}" for n, v in zip(names, rows[0]) if v)
    return "\n".join(", ".join(v for v in r if v) for r in rows)


def lines_of(table: dict[str, Any], evidence: str, text: str, whole_at, kept: dict[str, str] | None = None) -> tuple[list[list[str]], str]:
    """The line of the page each value stands on, and what is wrong when one does not stand there. ``kept``: values noted on
    earlier pages with their lines, and under "" the task, whose words may then name the things compared."""
    lines = [x for x in (squash(x) for x in text.split("\n")) if x]
    said = [squash(x) for x in evidence.split("\n")]
    where: dict[str, list[int]] = {}
    out: list[list[str]] = []
    for n, row in enumerate(table["rows"]):
        spots: list[list[int]] = []
        known: dict[int, str] = {}
        for i, v in enumerate(row):
            if kept and v and (v.lower() in kept or from_task(v, kept[""])):
                known[i] = kept.get(v.lower(), kept[""])
                spots.append([])
                continue
            if v not in where:
                where[v] = [k for k, x in enumerate(lines) if whole_at(v, x) >= 0] if v else []
            hits = where[v]
            if v and not hits:
                return [], f"{v[:80]!r} is not on the page as a whole value"
            if len(table["rows"]) == 1 and i < len(said) and said[i]:  # a fact: the line it was read from
                hits = [k for k in hits if said[i].lower() == lines[k].lower()] or [k for k in hits if said[i].lower() in lines[k].lower()]
                if not hits:
                    return [], f"the line {said[i][:80]!r} with {v[:40]!r} in it is not on the page"
            spots.append(hits)
        full = [s for s in spots if s]
        if not kept and len(table["rows"]) > 1 and len(full) > 1 and not any(
                all(any(abs(k - k0) <= APART for k in s) for s in full[1:]) for k0 in full[0]):
            return [], f"the values of row {n + 1} do not stand together on the page"
        # the line that is the value itself before one that only holds it
        out.append([known.get(i) or (min((lines[k] for k in s), key=len) if s else "") for i, s in enumerate(spots)])
    return out, ""


def from_task(value: str, task: str) -> bool:
    """Is this value the task's own word for a thing (the label of its row), and not something that the page says about it?"""
    return bool(re.search(r"[^\W\d_]{2}", value) and re.search(rf"(?<!\w){re.escape(value)}(?!\w)", re.sub(r"https?://\S+", " ", task), re.I))


_DECIDES = re.compile(
    r"\b(?:which|who|whose|whether|or|\w+er than|cheaper|dearer|bigger|larger|smaller|taller|shorter|longer|higher|lower|older|newer|younger|faster|"
    r"slower|heavier|lighter|greater|better|worse|earlier|later|closer|nearer|more|less|fewer|most|least|best|worst|"
    r"(?!(?:interest|request|forest|harvest)\b)\w{4,}est|wins?)\b", re.I)


def decides(task: str, named: Iterable[str] = ()) -> bool:
    """Does the task want to know which of the things it names it is ("which is cheaper")? Next time it may be another one."""
    words = re.sub(r"https?://\S+", " ", task)
    for v in sorted(named, key=len, reverse=True):
        words = re.sub(re.escape(v), " ", words, flags=re.I)
    return bool(_DECIDES.search(words))


def everything(task: str) -> bool:
    return bool(re.search(r"\b(?:all|every|each|whole|entire|complete)\b", re.sub(r"https?://\S+", " ", task), re.I))


def one_page(task: str) -> bool:
    """Does the task itself keep to one page of the list?"""
    return bool(re.search(r"\b(?:this|first|front|home|start|landing|main|same|current|the) ?page\b(?! \d)", re.sub(r"https?://\S+", " ", task), re.I))


def says_how_many(task: str, n: int) -> bool:
    """Does the task itself say that there are to be ``n`` of them ("the first five")?"""
    words = re.sub(r"https?://\S+", " ", task.lower())
    return bool(re.search(rf"(?<![\w.,$£€-]){n}(?![.,]?\w|%)", words) or n <= len(_NUMBERS) and re.search(rf"\b{_NUMBERS[n - 1]}\b", words))


def picks(task: str, params: dict[str, str]) -> bool:
    """Does the task choose among the things ("under $20", "the cheapest", "with free delivery")? Then a place in the list
    proves nothing about what stands there next time. What the route itself searched or filtered for is no such choice."""
    words = re.sub(r"https?://\S+", " ", task)
    for v in sorted(params.values(), key=len, reverse=True):
        words = re.sub(rf"\b(?:in|on|from|by|with|for)\s+(?:the\s+)?[\"']?{re.escape(v)}", " ", words, flags=re.I)
    return bool(_PICKS.search(words))


# A list on the page: `box` holds the blocks, one block (with what follows it up to the next one) is one thing, and each
# fact is found the same way in every block: by a class that only it has there, or by its place.
_LIST = r"""
  const seen = e => !!e.getClientRects().length;
  const steady = c => c && !/\d|^(active|selected|hover|focus|open|show|first|last|odd|even)$/i.test(c);
  const tagged = e => e.tagName.toLowerCase() + [...e.classList].filter(steady).slice(0, 3).map(c => '.' + CSS.escape(c)).join('');
  const alike = (box, tag, cls) => [...box.children].filter(x => x.tagName === tag && seen(x) && cls.every(c => x.classList.contains(c)));
  const block = (kid, next) => { const out = [kid]; for (let x = kid.nextElementSibling; x && x !== next && out.length < 4; x = x.nextElementSibling) out.push(x); return out; };
  const said = e => { const t = norm(e.innerText); return whole(t, e) || t; };
  const single = sel => { let f = []; try { f = [...document.querySelectorAll(sel)].filter(seen); } catch (err) { return null; } return f.length === 1 ? f[0] : null; };
"""
LEARN_LIST_JS = "{" + _LIST + r"""
  const small = []; const byText = new Map();
  for (const e of document.body.querySelectorAll('*')) {
    if (e.children.length > 3 || (e.textContent || '').length > 400 || /^(SCRIPT|STYLE|NOSCRIPT)$/.test(e.tagName) || !vis(e)) continue;
    const t = low(e.innerText); if (!t) continue; small.push([e, t]);
    for (const k of new Set([t, low(said(e))])) byText.set(k, (byText.get(k) || []).filter(x => !x.contains(e)).concat([e])); }
  const cols = rows[0].map((_, c) => rows.map(r => low(r[c])));
  let kids = null, box = null;
  const starts = cols.map(col => col.map(w => byText.get(w) || [])).filter(x => x.every(f => f.length === 1)).map(x => x.map(f => f[0]));
  if (!starts.length) {  // the same name in several rows: the smallest block with all of a row's values, each after the last one
    const all = []; let last = null;
    for (const r of rows) { const f = r.map(v => byText.get(low(v)) || []);
      last = f[0].map(e => { while (e && !f.every(g => g.some(x => e.contains(x)))) e = e.parentElement; return e; })
        .find(e => e && e !== document.body && (!last || !e.contains(last) && last.compareDocumentPosition(e) & 4 && !last.contains(e)));
      if (!last) return null; all.push(last); }
    starts.push(all); }
  for (const els of starts) {
    let b = els[0].parentElement; while (b && !els.every(e => b.contains(e) && b !== e)) b = b.parentElement;
    if (!b) continue;
    const ks = els.map(e => { while (e.parentElement !== b) e = e.parentElement; return e; });
    if (new Set(ks).size !== ks.length || ks.some(k => k.tagName !== ks[0].tagName)) continue;
    kids = ks; box = b; break; }
  if (!kids) return null;
  const cls = [...kids[0].classList].filter(c => steady(c) && kids.every(k => k.classList.contains(c)));
  const like = alike(box, kids[0].tagName, cls); const at = kids.map(k => like.indexOf(k));
  if (at.some((n, i) => n !== at[0] + i)) return null;  // not so many in a row: the model chose among them
  if (like.slice(0, at[0]).some(k => !k.querySelector('th'))) return null;  // only a table's head may stand before them
  const blocks = at.map(n => block(like[n], like[n + 1]));
  const ways = (bl, e) => { const j = bl.findIndex(r => r.contains(e)); if (j < 0) return []; const r = bl[j], out = []; const t = tagged(e);
    if (e !== r && t.includes('.') && [...r.querySelectorAll(t)].filter(seen).length === 1) out.push(['c', j, t]);
    const steps = []; for (let x = e; x !== r; x = x.parentElement) steps.unshift([...x.parentElement.children].indexOf(x) + ':' + x.tagName);
    out.push(['p', j, steps.join('/')]); return out; };
  const digit = c => /\d/.test(c);
  const facts = [];
  for (const col of cols) {
    let common = null;
    blocks.forEach((bl, i) => { const w = col[i]; const here = new Map();
      for (const [e, t] of small) { if (!bl.some(r => r.contains(e))) continue;
        let pre = '', post = ''; if (t !== w && low(said(e)) !== w) { const k = w ? t.indexOf(w) : -1; if (k < 0 || t.length > 100) continue;
          pre = t.slice(0, k); post = t.slice(k + w.length); if (digit(w[0]) && digit(pre.slice(-1)) || digit(w.slice(-1)) && /^[.,]?\d/.test(post)) continue; }
        for (const way of ways(bl, e)) { const key = JSON.stringify([...way, pre, post]); if (!here.has(key)) here.set(key, pre.length + post.length); } }
      common = common === null ? here : new Map([...common].filter(([k]) => here.has(k))); });
    if (!common || !common.size) return null;
    const best = [...common].sort((a, b) => a[1] - b[1] || (a[0] < b[0] ? -1 : 1))[0][0];  // the bare value first, then a class before a place
    facts.push([...JSON.parse(best), col.every(digit)]); }
  const id = []; let top = box; const steps = [];
  if (box !== document.body) { const own = tagged(box); if (own.includes('.') && single(own) === box) id.push(own); }
  while (top && top !== document.body && !(top.id && steady(top.id))) { const x = top; const kin = [...x.parentElement.children].filter(y => y.tagName === x.tagName);
    steps.unshift(x.tagName.toLowerCase() + (kin.length > 1 ? ':nth-of-type(' + (kin.indexOf(x) + 1) + ')' : '')); top = x.parentElement; }
  if (!top) return null;
  id.push([top === document.body ? 'body' : '#' + CSS.escape(top.id), ...steps].join(' > '));
  const boxes = id.filter(s => single(s) === box); if (!boxes.length) return null;
  return { boxes, tag: kids[0].tagName, cls, before: at[0], count: like.length, facts }; }
"""
READ_LIST_JS = "{" + _LIST + r"""
  const box = spec.boxes.map(single).find(x => x); if (!box) return null;
  const like = alike(box, spec.tag, spec.cls); const rows = [], holes = [], full = [];
  if (like.slice(0, spec.before).some(k => !k.querySelector('th'))) return null;
  for (let n = spec.before; n < Math.min(like.length, spec.before + (spec.rows || 1e9)); n++) { const bl = block(like[n], like[n + 1]); const row = []; let holed = false;
    for (const [kind, j, way, pre, post, number] of spec.facts) { const r = bl[j]; let e = null;
      if (r && kind === 'c') { const f = [...r.querySelectorAll(way)].filter(seen); e = f.length === 1 ? f[0] : null; 
        if (!f.length && !spec.rows) { row.push(''); holed = true; continue; } }  // it has none
      else if (r) { e = r; for (const s of way ? way.split('/') : []) { const [k, tag] = s.split(':'); e = e && e.children[+k]; if (!e || e.tagName !== tag) { e = null; break; } } }
      if (!e || !seen(e)) return { count: like.length, rows: null };
      let v = pre || post ? norm(e.innerText) : whole(norm(e.innerText), e); const t = low(v);
      if (!v || !t.startsWith(pre) || !t.endsWith(post) || t.length <= pre.length + post.length) return { count: like.length, rows: null };
      v = norm(v.slice(pre.length, v.length - post.length)); if (number && !/\d/.test(v)) return { count: like.length, rows: null };
      row.push(v); }
    (holed ? holes : full).push(bl); rows.push(row); }
  // A thing without the fact has a line less than any that has it. As many lines: the fact is there in another form ("Sold out").
  const tall = bl => bl.map(x => x.innerText).join('\n').split('\n').filter(norm).length;
  if (holes.length && !(full.length && Math.max(...holes.map(tall)) < Math.min(...full.map(tall)))) return { count: like.length, rows: null };
  return { count: like.length, rows }; }
"""


UNCUT_JS = r"""
  const out = {}; const all = [...document.body.querySelectorAll('*')].filter(e => e.children.length <= 3 && /(\.{3}|\u2026)\s*$/.test(e.textContent || '') && vis(e));
  for (const v of cut) { const got = new Set(all.filter(e => low(e.innerText) === low(v)).map(e => whole(norm(e.innerText), e)).filter(x => x));
    if (got.size === 1) out[v] = [...got][0]; }
  return out;
"""


# The control that shows the next part of a list: the one with the saved name (or the number of the next page), or with no
# name anything so called, that stands nearest after the list, else nearest before it. Dead: this is the last page.
NEXT_JS = "{" + _LIST + r"""
  const box = spec.boxes.map(single).find(x => x); if (!box) return null;
  const like = alike(box, spec.tag, spec.cls), last = like[like.length - 1] || box, first = like[spec.before] || box;
  const usual = /^(?:next(?: page| results)?|(?:load|show|view|see) more(?: (?:results|products|items|posts))?|more results|older posts)\W*$/i;
  const number = /^\d+$/.test(name), want = number ? String(page) : maskd(name);
  const names = e => [nameOf(e), norm(e.innerText), norm(e.getAttribute('title'))].filter(Boolean);
  const fits = e => names(e).some(n => !name ? usual.test(n) : number ? n === want || new RegExp('^(?:go to )?page ' + want + '$', 'i').test(n) : maskd(n) === want || want.length > 3 && maskd(n).startsWith(want + ' '));
  const all = [...new Set([...listed(), ...document.querySelectorAll('button,a,[role=button]')])].filter(e => vis(e) && !like.some(k => k.contains(e)));
  let hit = all.filter(fits); if (!hit.length && !number) hit = all.filter(e => e.matches('a[rel~=next]'));
  if (!hit.length) return null;
  const after = hit.filter(e => last.compareDocumentPosition(e) & 4), before = hit.filter(e => e.compareDocumentPosition(first) & 4);
  const e = after.length ? after[0] : spec.under || !name ? null : before[before.length - 1]; if (!e) return null;  // once under the list, always there
  const dead = x => x.disabled || x.getAttribute('aria-disabled') === 'true' || [...x.classList].some(c => /(?:^|[-_])(?:disabled|inactive)$/i.test(c));
  if (dead(e) || e.parentElement && e.parentElement.children.length < 3 && dead(e.parentElement) || getComputedStyle(e).pointerEvents === 'none') return { dead: true };
  every('[data-compass-next]').forEach(x => x.removeAttribute('data-compass-next')); e.setAttribute('data-compass-next', '1');
  return { sel: '[data-compass-next="1"]', name: nameOf(e) || names(e)[0] || 'next', under: !!after.length }; }
"""


RECUT_JS = r"""
  const out = {}; for (const e of document.body.querySelectorAll('*')) { if (e.children.length > 3 || !/(\.{3}|\u2026)\s*$/.test(e.textContent || '') || !vis(e)) continue;
    const t = norm(e.innerText), all = whole(t, e); if (all && all !== t && full.some(v => low(v) === low(all))) out[low(all)] = t; }
  return out;
"""


def rows_now(spec: dict[str, Any], got: dict[str, Any] | None) -> list[list[str]] | None:
    """What a repeat may report: every row whole, and as many things as there were, unless the task says how many it wants."""
    rows = (got or {}).get("rows")
    if not rows or len(rows) != spec["rows"] or not (got["count"] == spec["count"] or spec["said"]):
        return None
    return rows
