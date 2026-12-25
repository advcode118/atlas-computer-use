"""What a form already said when it was used: the radio button that stood on "Male", the list that stood on "Seattle".

The model leaves such a control alone, so no step has that value, and the saved route could only be done again for the very same
task: for "Female" it would send "Male". Here the control becomes a step of its own, before the form is sent, when it is beyond
doubt which one it is: a radio button or a list, whose words stand nowhere else on the page. In doubt nothing is added, and the
route stays as untrusted as it was. Only for a task that looks something up (``guards.only_asks``), never for one that books."""
from __future__ import annotations

import re
import time
from typing import Any

from compass.actions import _PRELUDE, _low, same_option, squash, templatize, value_in
from compass.fields import dated, kind_of
from compass.guards import STAKES_JS, commits

MOST = 150  # controls in one form: with more nobody can say which one is meant

# The radio buttons and lists of the form that the clicked thing belongs to, with what they show now, and what else on the page says
# the same: text, other controls, what is sent unseen. Without a <form>: of the smallest block that has the clicked thing and a list or radio.
HELD_JS = "(e) => {" + _PRELUDE + r"""
  if (/^(option|tab|radio|checkbox|switch|menuitem|menuitemradio|menuitemcheckbox|combobox|treeitem)$/.test(roleOf(e))) return null;
  const mine = 'select,input[type=radio]', form = e.form || closestDeep(e, 'form'); let root = form;
  for (let p = above(e); !root && p; p = above(p)) if (allDeep(p, mine).length) root = p;
  if (!root) return null;
  const all = [...new Set([...allDeep(root, mine), ...(form ? [...form.elements].filter(x => x.matches(mine)) : [])])].filter(x => !x.multiple);
  if (all.length > %d) return { over: true };
  const css = v => v.replace(/["\\]/g, '\\$&');
  const groupOf = x => x.name && !/\d{5,}|[0-9a-f]{8,}/i.test(x.name) ? 'input[type="radio"][name="' + css(x.name) + '"]' : '';
  const titled = x => { const g = x.closest('[role=radiogroup]'), f = x.closest('fieldset'), l = f && f.querySelector('legend'); return norm([g && labelOf(g), l && l.innerText].filter(Boolean).join(' ')); };
  const labels = new Set(), out = [];
  all.forEach((x, i) => { const radio = x.type === 'radio', own = radio && (x.closest('label') || (x.id && x.getRootNode().querySelector('label[for="' + CSS.escape(x.id) + '"]')));
    const seen = vis(x) || !!own && vis(own); if (radio) { labels.add(x); if (own) labels.add(own); }
    const on = radio && x.checked, name = nameOf(x), group = radio ? groupOf(x) : '';
    const o = { i, kind: radio ? 'radio' : 'list', shows: radio ? (on ? name : '') : norm((x.selectedOptions[0] || {}).text), type: (x.getAttribute('type') || '').toLowerCase(), group,
      ids: [x.id && '#' + CSS.escape(x.id), x.getAttribute('name') && '[name="' + css(x.getAttribute('name')) + '"]'].filter(Boolean), field: norm([radio ? titled(x) : name, x.getAttribute('name'), x.id].filter(Boolean).join(' ')),
      offers: radio ? [name] : [...x.options].slice(0, 400).map(o => norm(o.text)), busy: !!x.disabled, own: radio ? '' : x.value,
      off: !seen || x.disabled && radio || x.getAttribute('aria-disabled') === 'true' || !form && !!x.form };
    if (o.shows && !o.off) {
      o.about = (%s)(x);
      if (radio) { let kin = []; try { kin = every(group || ':not(*)').filter(vis).filter(m => low(nameOf(m)) === low(name)); } catch (err) {} o.off = kin.length !== 1 || kin[0] !== x; }
      else for (const near of ['', undefined]) { const sp = specOf(x); if (near === '') sp.near = ''; const [hit] = findAll(sp); if (hit.length === 1 && hit[0] === x) { o.spec = sp; break; } } }
    out.push(o); });
  const words = t => (low(t).match(/\p{L}+|\d+/gu) || []).map(w => w.replace(/^0+(?=\d)/, '')), said = out.filter(o => /\p{L}{3}/u.test(o.shows)).map(o => words(o.shows)), more = new Set(), known = new Set(all);
  const add = t => { t = norm(t); if (!t) return; const has = new Set(words(t)); if (said.some(s => s.every(w => has.has(w)))) more.add(t.slice(0, 2000)); };
  for (const x of every('input,textarea,select,[aria-valuetext],[aria-valuenow]')) { if (known.has(x) || x.type === 'password') continue; const hidden = x.type === 'hidden'; if (!hidden && !vis(x)) continue;
    if (x.tagName === 'SELECT') for (const o of [...x.options].slice(0, 400)) add(o.text); else if (!hidden || (x.value || '').length < 80) add(x.value || x.getAttribute('aria-valuetext') || x.getAttribute('aria-valuenow') || ''); }
  for (const r of [document, ...rootsIn(document.documentElement)]) { const walk = document.createTreeWalker(r, NodeFilter.SHOW_TEXT);
    for (let n = walk.nextNode(); n; n = walk.nextNode()) { let p = n.parentElement; if (!n.data.trim() || !p || p.closest('script,style,noscript,option,textarea') || !vis(p)) continue;
      for (; p && !labels.has(p); p = p.parentElement); if (!p) add(n.data); } }
  return more.size > 400 ? { over: true } : { controls: out, more: [...more] };
}""" % (MOST, STAKES_JS)


def held(tab: Any, sel: str, task: str = "", most_s: float = 5.0) -> dict[str, Any] | None:
    """The radio buttons and lists of the form that a click on ``sel`` (or a key press where the cursor is) belongs to, and what
    else says the same. None: no form. {"over": True}: too much to tell. A list that shows a value of the task and is put away for a
    moment, while the page is busy, is waited for. If it stays so, the page has made the choice itself and lets nobody change it."""
    look = lambda t: tab._of(tab._in(t, sel).locator(sel).first, HELD_JS) if sel else t.evaluate(f"() => ({HELD_JS})(document.activeElement || document.body)")  # noqa: E731
    end, got = time.monotonic() + most_s, tab.on(look)
    while any(c["busy"] and len(c["shows"]) > 2 and _low(c["shows"]) in _low(task) for c in (got or {}).get("controls") or []) and time.monotonic() < end:
        tab.on(lambda t: t.wait_for_timeout(100))
        got = tab.on(look)
    return got


def _words(text: str) -> str:
    return re.sub(r"(?<=[^\W\d_])[\s\u2010-\u2013-]+(?=[^\W\d_])", " ", _low(text))


def _says(value: str, text: str) -> bool:
    """Does a text say the value, alone or among other words?"""
    return bool(text) and (same_option(text, value, True) or value_in(text, {"x": value}) or dated(text, value) or
                           bool(re.search(rf"(?<![^\W_]){re.escape(_words(value))}(?![^\W_])", _words(text))))


_LANGUAGE = re.compile(r"\b(?:site|page|display|interface|ui|shop|store|preferred|your|change|select)\b.*\b(?:language|currency|country|region)\b|^\W*(?:language|locale|lang)\b", re.I)  # of the site, not of the task


def _which(name: str, value: str, held_: dict[str, Any]) -> dict[str, Any] | None:
    """The one control of a form that shows this value of the task and is meant by it, or None."""
    from compass.act_runner import called_like

    controls = held_["controls"]
    shown = [c for c in controls if _says(value, c["shows"])]
    if len(shown) != 1 or any(_says(value, x) for x in held_["more"]):
        return None
    c = shown[0]
    if c["off"] or c["used"] or not (c["group"] if c["kind"] == "radio" else c.get("spec")) or not (
            _words(c["shows"]) == _words(value) or c["kind"] == "list" and same_option(c["shows"], value)):
        return None
    if commits("click", "", {**(c.get("about") or {}), **({"name": c["shows"]} if c["kind"] == "radio" else {})}):
        return None  # to set it is itself something the user is asked about
    others = [x for x in controls if x is not c and not x["used"] and not (c["group"] and x["group"] == c["group"])]
    if _LANGUAGE.search(c["field"]):
        return None
    if any(called_like(name, x["field"]) for x in others) and not called_like(name, c["field"]):
        return None  # "colour" goes by the list "Colour", whatever this one happens to say
    return None if any(_says(value, o) for x in others for o in x["offers"]) else c  # another list has it too, and nobody set that one


def with_presets(rows: list[dict[str, Any]], idle: dict[str, str]) -> list[dict[str, Any]] | None:
    """The steps of a first visit with one more for each value in ``idle`` (values that no step uses) that a control of the form
    showed all along, before the first step that sent that form. None when there is none."""
    if any((r.get("held") or {}).get("over") for r in rows):
        return None
    if any((r.get("target") or {}).get("role") in ("option", "menuitemradio", "menuitemcheckbox", "gridcell", "treeitem", "switch") for r in rows if r["verb"] == "click"):
        return None  # it was chosen in a list that the page draws: whether that still stands as the form is sent cannot be read
    # the steps so far say which controls they set
    cands = lambda r: {c[c.index("[name="):] if "[name=" in c else c for c in (r.get("target") or {}).get("cands") or []}  # noqa: E731
    did = lambda at: set().union(*(cands(r) for r in rows[:at] if r["verb"] in ("fill", "choose", "check", "uncheck") or r["verb"] == "click" and (r.get("target") or {}).get("role") == "radio"))  # noqa: E731
    looks = []
    for at, r in enumerate(rows):
        if r.get("held") and not (r.get("turn") and any(x.get("day") for x in rows[at:])):  # that only turns the pages of a calendar
            set_ = [c for c in r["held"]["controls"] if set(c["ids"]) & did(at)]
            groups = {c["group"] for c in set_} - {""}
            looks.append((at, {**r, "held": {**r["held"], "controls": [{**c, "used": c in set_ or c["group"] in groups} for c in r["held"]["controls"]]}}))
    adds: dict[int, list[tuple[int, dict]]] = {}
    for name, value in idle.items():
        if kind_of(value) in ("number", "time", "day", "month") or not re.search(r"[^\W\d_]{3}", value):
            continue  # such a value says little: two nights are not two guests
        where = [(at, r) for at, r in looks if any(_says(value, c["shows"]) for c in r["held"]["controls"])]
        got = [_which(name, value, r["held"]) for _, r in where]
        if not where or None in got or len({(c["kind"], c["group"], c["field"]) for c in got}) != 1:
            continue  # shown by two, or by another one later on
        (at, row), c = where[0], got[0]
        frame = {k: (row.get("target") or {})[k] for k in ("frame",) if (row.get("target") or {}).get(k)}
        if c["kind"] == "radio":
            step = {"verb": "check", "value": "", "target": {"role": "radio", "name": "{" + name + "}", "near": "", "tag": "", "type": c["type"], "cands": [], "group": c["group"], **frame}}
        else:
            step = {"verb": "choose", "value": c["shows"], "gap": "{" + name + "}", "target": {**c["spec"], **frame}}
        adds.setdefault(at, []).append((c["i"], {**step, "preset": True, **({"locked": True} if c["busy"] else {}), **({"own": c["own"]} if c.get("own") else {}), "ok": True, "asks": True, "after": {}, "before": row.get("before") or "",
                                                 "url_before": row.get("url_before"), "url_after": row.get("url_before")}))
    if len({(at, i) for at, these in adds.items() for i, _ in these}) != sum(map(len, adds.values())):
        return None  # two values of the task in one control
    return [x for at, r in enumerate(rows) for x in (*(s for _, s in sorted(adds.get(at, []), key=lambda p: p[0])), r)] if adds else None


_LITTLE = {"a", "an", "the", "of", "per", "for", "in", "on", "at", "to", "is", "are", "and", "or", "by", "with", "from"}


def its_own(answer: str, evidence: str, text: str, task: str, params: dict[str, str]) -> bool:
    """Is the line of an answer known by what the task says, where the page has more lines like it? A result page may list the number of
    men and of women, of all months or fares, whichever was chosen: "Main cabin $120" is no line for "business". The words that tell
    its line from the others have to be a value of the task, or words that the task says besides ("Maintenance: 2,148"). True when
    there is no other line like it."""
    answer, evidence = squash(answer), squash(evidence)
    lines = [x for x in str(text or "").split("\n") if squash(x)]
    at = [i for i, x in enumerate(lines) if _low(x) == _low(evidence)] or [i for i, x in enumerate(lines) if _low(evidence) in _low(x)]
    if not at or not answer or _low(answer) not in _low(lines[at[0]]):
        return False
    digits = bool(re.search(r"\d", answer))
    like = re.compile(r"(?<![\w.,:])" + re.sub(r"\d[\d.,:]*", lambda _: r"\d[\d.,:]*", re.escape(_low(answer)).replace("\\,", ",").replace("\\:", ":").replace("\\.", ".")) + r"(?!\w)") if digits else None
    words = lambda x: [w for w in re.findall(r"[^\W\d_]+|\d+", _low(x)) if w not in _LITTLE]  # noqa: E731
    line, tabs = lines[at[0]], lines[at[0]].count("\t")
    alone = _low(line) == _low(answer)

    def label(i: int) -> str:
        """What a line says besides its value; of a line that is only a value, the lines around it."""
        x = _low(lines[i])
        rest = like.sub(" ", x) if like else x.replace(_low(answer), " ") if _low(answer) in x else x
        if words(rest):
            return rest
        return " ".join(_low(lines[j]) for j in (i - 1, i + 1) if 0 <= j < len(lines) and not (like and words(lines[j]) and not words(like.sub(" ", _low(lines[j])))))
    if like:
        if len({m[0] for m in like.finditer(_low(line))}) > 1:
            return False  # two of them in one line: which is which goes by the column
        others = [i for i, x in enumerate(lines) if x.count("\t") == tabs and (m := like.search(_low(x))) and m[0] != _low(answer)]
    elif alone:
        return False  # a word by itself: nobody can say which other words are like it
    else:
        others = [i for i, x in enumerate(lines) if i not in at and x.count("\t") == tabs and (tabs or ":" in line and ":" in x)]
    if not others:
        return True
    mine, theirs = label(at[0]), [set(words(label(i))) for i in others]
    left = dict.fromkeys(w for w in words(mine) if alone or not all(w in t for t in theirs))  # alone: the lines around may be another's label
    if not left or any(set(words(mine)) <= t for t in theirs):
        return False
    gapless = lambda x: re.sub(r"\{[^{}]*\}", " ", templatize(x, params))  # noqa: E731
    said, own = set(words(gapless(re.sub(r"https?://\S+", " ", task)))), set(words(gapless(mine)))
    near = lambda w: w in said or w.isalpha() and len(w) > 2 and any(x.isalpha() and (x.startswith(w) or len(x) > 3 and w.startswith(x) or len(w) > 5 and x[:5] == w[:5]) for x in said)  # noqa: E731
    return all(w not in own or near(w) for w in left)


def names(rows: list[dict[str, Any]]) -> set[str]:
    """The values that the added steps set."""
    return {n for r in rows if r.get("preset") for n in re.findall(r"\{(\w+)", f"{r.get('gap') or ''} {(r.get('target') or {}).get('name') if r['verb'] == 'check' else ''}")}
