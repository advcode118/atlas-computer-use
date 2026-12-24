"""What a form already said when it was used: the radio button that stood on "Male", the list that stood on "Seattle".

The model leaves such a control alone, so no step has that value, and the saved route could only be done again for the very same
task: for "Female" it would send "Male". Here the control becomes a step of its own, before the form is sent, when it is beyond
doubt which one it is. In doubt nothing is added, and the route stays as untrusted as it was."""
from __future__ import annotations

import re
import time
from typing import Any

from compass.actions import _PRELUDE, _low, part_of, same_option, value_in
from compass.fields import as_field, date_gaps, dated, kind_of, lists_months
from compass.guards import STAKES_JS, commits

MOST = 150  # controls in one form: with more nobody can say which one is meant

MARK_JS = "e => e.setAttribute('data-compass-u', '1')"  # a control that a step has set

# Every control of the form that the clicked thing belongs to, with what it shows now. Without a <form>: of the smallest block that
# holds the clicked thing and a control that was set.
HELD_JS = "(e) => {" + _PRELUDE + r"""
  if (/^(option|tab|radio|checkbox|switch|menuitem|menuitemradio|menuitemcheckbox|combobox|treeitem)$/.test(roleOf(e))) return [];
  const form = e.form || closestDeep(e, 'form'); let root = form;
  for (let p = above(e); !root && p; p = above(p)) if (allDeep(p, '[data-compass-u]').length) root = p;
  if (!root) return [];
  const all = [...new Set([...allDeep(root, 'input,select,textarea,[role=radio],[role=checkbox],[role=switch],[role=combobox],[role=spinbutton],[aria-haspopup=listbox]'),
    ...(form ? [...form.elements] : [])])].filter(x => ['INPUT', 'SELECT', 'TEXTAREA'].includes(x.tagName) ? !/^(hidden|submit|button|reset|image|file|password)$/.test(x.type) : x.getAttribute('role') || x.getAttribute('aria-haspopup'));
  if (all.length > %d) return null;
  const css = v => v.replace(/["\\]/g, '\\$&');
  const groupOf = x => { if (x.tagName === 'INPUT') return x.name && !/\d{5,}|[0-9a-f]{8,}/i.test(x.name) ? 'input[type="radio"][name="' + css(x.name) + '"]' : '';
    const g = x.closest('[role=radiogroup]'); if (!g) return ''; const said = g.getAttribute('aria-label');
    return g.id && !/\d{3,}/.test(g.id) ? '#' + CSS.escape(g.id) + ' [role=radio]' : said ? '[role=radiogroup][aria-label="' + css(said) + '"] [role=radio]' : ''; };
  const titled = x => { const g = x.closest('[role=radiogroup]'), f = x.closest('fieldset'), l = f && f.querySelector('legend'); return norm([g && labelOf(g), l && l.innerText].filter(Boolean).join(' ')); };
  // the lines that only this control and its label are on: what stands near another control may be one of them
  const linesOf = (x, members) => { let b = above(x); while (b && !members.every(m => b.contains(m))) b = above(b); const up = b && b.closest('tr');
    const from = up && (up.innerText || '').length <= 200 ? up : b; return (x.tagName === 'SELECT' ? [...x.options].map(o => o.text) : members.length > 1 && from ? (from.innerText || '').split('\n') : [])
      .map(norm).filter(l => l && lineCount().get(low(l)) === 1).map(l => l.slice(0, 60)); };
  const out = [];
  all.forEach((x, i) => { const role = roleOf(x), t = x.tagName, radio = role === 'radio', tick = ['checkbox', 'switch'].includes(role), type = (x.getAttribute('type') || '').toLowerCase();
    const own = x.closest('label') || (x.id && x.getRootNode().querySelector('label[for="' + CSS.escape(x.id) + '"]'));
    const seen = vis(x); if (!seen && !((radio || tick) && own && vis(own))) return;
    const on = radio || tick ? !!(x.checked || x.getAttribute('aria-checked') === 'true') : false, name = nameOf(x);
    const kind = radio ? 'radio' : tick ? 'tick' : t === 'SELECT' && !x.multiple ? 'list' : ['INPUT', 'TEXTAREA'].includes(t) && type !== 'range' ? 'box' : 'drawn';
    const shows = radio || tick ? (on ? name : '') : kind === 'list' ? norm((x.selectedOptions[0] || {}).text) : t === 'SELECT' ? [...x.selectedOptions].map(o => norm(o.text)).join('; ') :
      kind === 'box' ? norm(x.value) : norm(x.value || x.getAttribute('aria-valuetext') || x.getAttribute('aria-valuenow') || x.innerText).slice(0, 200);
    const group = radio ? groupOf(x) : '';
    const o = { i, kind, shows, on, type, group, ids: [x.id && '#' + CSS.escape(x.id), x.getAttribute('name') && '[name="' + css(x.getAttribute('name')) + '"]'].filter(Boolean), field: norm([radio || tick ? titled(x) : name, x.getAttribute('name'), x.id].filter(Boolean).join(' ')),
      offers: t === 'SELECT' ? [...x.options].slice(0, 400).map(o => norm(o.text)) : radio || tick ? [name] : [],
      used: x.hasAttribute('data-compass-u') || !!group && every(group).some(m => m.hasAttribute('data-compass-u') && m.form === x.form),
      lines: shows && (radio && group || t === 'SELECT') ? linesOf(x, group ? every(group).filter(vis) : [x]).slice(0, 400) : [],
      off: !seen || x.disabled && t !== 'SELECT' || x.readOnly || x.getAttribute('aria-disabled') === 'true' || !form && !!x.form,
      busy: !!x.disabled, own: kind === 'list' ? x.value : '', personal: /^(email|tel)$/.test(type) || /^cc-|password|one-time/.test(x.autocomplete || '') };
    if (shows && !o.off && !o.used) {
      o.about = (%s)(x);
      if (radio) { let kin = []; try { kin = every(group || ':not(*)').filter(vis).filter(m => low(nameOf(m)) === low(name)); } catch (err) {} o.off = kin.length !== 1 || kin[0] !== x; }
      else for (const near of ['', undefined]) { const sp = specOf(x); if (near === '') sp.near = ''; const [hit] = findAll(sp); if (hit.length === 1 && hit[0] === x) { o.spec = sp; break; } } }
    out.push(o); });
  return out;
}""" % (MOST, STAKES_JS)


def held(tab: Any, sel: str, task: str = "", most_s: float = 5.0) -> list[dict[str, Any]] | None:
    """The controls of the form that a click on ``sel`` (or a key press where the cursor is) belongs to. None: too many to tell.
    One that shows a value of the task and is put away for a moment, while the page is busy, is waited for. If a list stays so, the
    page has made the choice itself (the one port that boats go to from there) and lets nobody change it."""
    look = lambda t: tab._of(tab._in(t, sel).locator(sel).first, HELD_JS) if sel else t.evaluate(f"() => ({HELD_JS})(document.activeElement || document.body)")  # noqa: E731
    end, got = time.monotonic() + most_s, tab.on(look)
    while any(c.get("busy") and not c["used"] and len(c["shows"]) > 2 and _low(c["shows"]) in _low(task) for c in got or []) and time.monotonic() < end:
        tab.on(lambda t: t.wait_for_timeout(100))
        got = tab.on(look)
    return got


def mark(tab: Any, sel: str) -> None:
    """Note on the page that a step has set this control."""
    tab.on(lambda t: tab._of(tab._in(t, sel).locator(sel).first, MARK_JS))


def _words(text: str) -> str:
    return re.sub(r"(?<=[^\W\d_])[\s\u2010-\u2013-]+(?=[^\W\d_])", " ", _low(text))


def _gap(name: str, value: str, c: dict[str, Any]) -> str:
    """The gap for what a control shows, when that is this value and nothing else: "2026-08-04" in a date box for "4 August 2026"."""
    shows, one = c["shows"], {name: value}
    if _low(shows) == _low(value) or c["kind"] == "radio" and _words(shows) == _words(value):
        return "{" + name + "}"
    if c["kind"] == "list" and same_option(shows, value, lists_months(c["offers"])):
        return "{" + name + "}"
    if c["kind"] in ("radio", "tick", "drawn"):
        return ""
    if re.fullmatch(r"\{\w+(?::\w+)?\}", gap := date_gaps(shows, one)):  # as this page writes it
        return gap
    if c["type"] in ("date", "time", "datetime-local", "month", "number"):
        try:
            if as_field(c["type"], value) == shows and (c["type"] != "month" or kind_of(value) == "month"):
                return "{" + name + "}"
        except ValueError:
            pass
    part = part_of(shows, one)
    return part if re.fullmatch(r"\{\w+:(?:plain|joined|digits)\}", part) else ""


def _says(value: str, c: dict[str, Any]) -> bool:
    """Does a control show the value, alone or among other words?"""
    shows = c["shows"]
    return bool(shows) and (bool(_gap("x", value, c)) or value_in(shows, {"x": value}) or dated(shows, value) or
                            bool(re.search(rf"(?<![\w.,]){re.escape(_low(value))}(?![\w]|[.,]\d)", _low(shows))))


def _which(name: str, value: str, controls: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The one control of a form that shows this value of the task and is meant by it, or None."""
    from compass.act_runner import called_like

    shown = [c for c in controls if _says(value, c)]
    if len(shown) != 1:
        return None
    c = shown[0]
    if c["off"] or c["used"] or c["personal"] or not _gap(name, value, c) or not (c["group"] if c["kind"] == "radio" else c.get("spec")):
        return None
    if commits("click", "", {**(c.get("about") or {}), **({"name": c["shows"]} if c["kind"] == "radio" else {})}):
        return None  # to set it is itself something the user is asked about
    if c.get("spec") and value_in(c["spec"].get("near") or "", {name: value}):
        return None
    others = [x for x in controls if x is not c and not x["used"] and not (c["group"] and x["group"] == c["group"])]
    own, alike = called_like(name, c["field"]), [x for x in others if called_like(name, x["field"])]
    if alike and not own:
        return None  # "guests" goes by the box "Guests", whatever this one happens to say
    if kind_of(value) in ("number", "time") or len(value) < 4:  # such a value says little: two nights are not two guests
        return c if own and not alike else None
    if any(same_option(o, value) for x in others for o in x["offers"]):
        return None  # another list has it too, and nobody set that one
    return c


def with_presets(rows: list[dict[str, Any]], idle: dict[str, str]) -> list[dict[str, Any]] | None:
    """The steps of a first visit with one more for each value in ``idle`` (values that no step uses) that a control of the form
    showed all along, before the first step that sent that form. None when there is none."""
    # a page that was loaded again has lost its marks: the steps so far say which controls they set
    did = lambda at: {c[c.index("[name="):] if "[name=" in c else c for r in rows[:at] if r["verb"] in ("fill", "choose", "check", "uncheck") for c in (r.get("target") or {}).get("cands") or []}  # noqa: E731
    looks = [(at, {**r, "held": r["held"] and [{**c, "used": c["used"] or bool(set(c.get("ids") or []) & did(at))} for c in r["held"]]}) for at, r in enumerate(rows) if "held" in r]
    adds: dict[int, list[tuple[int, dict]]] = {}
    for name, value in idle.items():
        if any(r["held"] is None for _, r in looks):
            return None
        where = [(at, r) for at, r in looks if any(_says(value, c) for c in r["held"])]
        got = [_which(name, value, r["held"]) for _, r in where]
        same = {(c["kind"], c["group"], c["field"]) for c in got if c}
        near = {_low(x) for r in rows for x in [(r.get("target") or {}).get("near")] if x and value_in(x, {name: value})}
        if got and got[0] and near - {_low(x) for x in got[0].get("lines") or []}:
            continue  # a step goes by this value in another place: the button in the row of "Seattle"
        if not where or None in got or len(same) != 1 or any(r.get("commits") for r in rows[:where[0][0]]):
            continue  # shown by two, or by another one later on, or sent already
        (at, row), c = where[0], got[0]
        frame = {k: (row.get("target") or {})[k] for k in ("frame",) if (row.get("target") or {}).get(k)}
        if c["kind"] == "radio":
            step = {"verb": "check", "value": "", "target": {"role": "radio", "name": "{" + name + "}", "near": "", "tag": "", "type": c["type"], "cands": [], "group": c["group"], **frame}}
        else:
            step = {"verb": "choose" if c["kind"] == "list" else "fill", "value": c["shows"], "gap": _gap(name, value, c), "target": {**c["spec"], **frame}}
        adds.setdefault(at, []).append((c["i"], {**step, "preset": True, **({"locked": True} if c.get("busy") else {}), **({"own": c["own"]} if c.get("own") else {}), "ok": True, "after": {}, "before": row.get("before") or "",
                                                 "url_before": row.get("url_before"), "url_after": row.get("url_before")}))
    if len({(at, i) for at, these in adds.items() for i, _ in these}) != sum(map(len, adds.values())):
        return None  # two values of the task in one control
    return [x for at, r in enumerate(rows) for x in (*(s for _, s in sorted(adds.get(at, []), key=lambda p: p[0])), r)] if adds else None


def names(rows: list[dict[str, Any]]) -> set[str]:
    """The values that the added steps set. Where one stands near another control it is only the label of its own."""
    return {n for r in rows if r.get("preset") for n in re.findall(r"\{(\w+)", f"{r.get('gap') or ''} {(r.get('target') or {}).get('name') if r['verb'] == 'check' else ''}")}
