"""Picks an option in a list the page draws itself: a button or a box that opens a list, with no ``<select>`` behind it.

Opens the list, finds the one option of that name (scrolling the list, or typing the name into a box that filters it) and
clicks it. Nothing else is clicked, and an option whose name would send, buy or delete something is not chosen this way."""
from __future__ import annotations

import contextlib
import re
import time
from typing import Any, Callable

from compass.actions import _PRELUDE, _low, is_code, same_option
from compass.fields import lists_months

# (el, mark) -> the options that show: [name, other names, off]. ``mark`` first notes the ones that stand on the page anyway.
OPTIONS_JS = "(el, how) => {" + _PRELUDE + r"""return (() => {
  const inner = el.matches('[aria-controls],[aria-owns]') ? el : el.querySelector('[aria-controls],[aria-owns]') || el;
  const ids = ((inner.getAttribute('aria-controls') || '') + ' ' + (inner.getAttribute('aria-owns') || '')).split(/\s+/).filter(Boolean);
  const own = ids.map(id => el.getRootNode().getElementById(id) || document.getElementById(id)).filter(Boolean);
  const plain = () => { const hit = every('li,[data-value],[class*="option" i],[class*="item" i]').filter(e => vis(e) && !['A', 'SELECT', 'OPTION'].includes(e.tagName) &&
    norm(e.innerText) && e.innerText.length <= 80 && !e.querySelector('a[href],input,button')); const set = new Set(hit); return hit.filter(e => ![...e.querySelectorAll('*')].some(x => set.has(x))); };
  if (how === 'before') {
    every('[data-compass-old]').forEach(e => e.removeAttribute('data-compass-old'));
    const isRole = e => ['option', 'menuitemradio', 'treeitem'].includes((e.getAttribute('role') || '').toLowerCase());
    const shown = e => {
      if (!e.getClientRects().length) return false;
      const s = getComputedStyle(e);
      return s.visibility !== 'hidden' && s.display !== 'none' && Number(s.opacity) !== 0;
    };
    every('[role=option],[role=menuitemradio],[role=treeitem],li,[data-value],[class*="option" i],[class*="item" i]').forEach(e => {
      if ((isRole(e) || !['A', 'SELECT', 'OPTION'].includes(e.tagName)) && shown(e)) e.setAttribute('data-compass-old', '1');
    });
    return [];
  }
  every('[data-compass-opt]').forEach(e => e.removeAttribute('data-compass-opt'));
  let opts = [];
  if (own.length) {
    for (const o of own) opts.push(...[...o.querySelectorAll('[role=option],[role=menuitemradio],[role=treeitem]')].filter(vis));
  }
  if (!opts.length) {
    const all = every('[role=option],[role=menuitemradio],[role=treeitem]').filter(vis);
    opts = all.filter(e => !e.hasAttribute('data-compass-old'));
    if (!opts.length) { const box = el.closest('[role=combobox],[role=listbox]') || el; opts = all.filter(e => box.contains(e)); }
  }
  const floats = e => { for (let b = e; b && b !== document.body; b = above(b)) if (/absolute|fixed/.test(getComputedStyle(b).position)) return true; return false; };
  if (!opts.length) opts = plain().filter(e => !e.hasAttribute('data-compass-old') && (el.contains(e) || floats(e)));  // no roles: what came up by the click
  const scrolled = o => { for (let b = o; b; b = above(b)) if (b.scrollHeight > b.clientHeight + 4 && /auto|scroll/.test(getComputedStyle(b).overflowY)) return b; return null; };
  const box = scrolled(opts[0]), on = () => { const was = box.scrollTop; box.scrollTop = was + Math.max(40, box.clientHeight * 0.8); return box.scrollTop > was + 1; };
  if (how === 'down') return !!box && on();
  if (how === 'top') { if (box) box.scrollTop = 0; return !!box; }
  if (how.startsWith('find:')) return (async () => {  // read on from here until something like that name comes up: [all names read, whether there is more]
    const bare = t => norm(t).toLowerCase().replace(/[^\p{L}\p{N}]+/gu, ' ').replace(/(\p{L}{3})s(?= |$)/gu, '$1').trim(), want = bare(how.slice(5)), read = [], late = performance.now() + 2500, nap = () => new Promise(r => setTimeout(r, 15));
    const role = opts[0] && opts[0].getAttribute('role'), rows = () => role ? [...box.querySelectorAll('[role="' + role + '"]')] : [...box.querySelectorAll('li,[data-value],[class*="option" i],[class*="item" i]')];
    const now = () => rows().map(e => norm(e.innerText || e.textContent));
    const there = () => rows().some(e => [e.innerText || e.textContent, e.getAttribute('aria-label'), e.getAttribute('data-value'), e.getAttribute('title')].some(t => t && bare(t).includes(want))); if (!box) return [read, false];
    while (performance.now() < late) { const was = now().join('\n'), tall = box.scrollHeight;
      if (!on()) { const end = performance.now() + 400; while (box.scrollHeight === tall && performance.now() < end) await nap(); if (box.scrollHeight === tall) return [read, false]; continue; }
      const end = performance.now() + 100; let is = now(); while (is.join('\n') === was && performance.now() < end) { await nap(); is = now(); }
      read.push(...is); if (there()) return [read, true]; }
    return [read, true]; })();
  return opts.map((e, n) => { e.setAttribute('data-compass-opt', String(n));
    return [norm(e.innerText || e.textContent), [e.getAttribute('aria-label'), e.getAttribute('data-value'), e.getAttribute('title'), (e.innerText || '').trim().split('\n')[0]].filter(Boolean).map(norm),
      e.getAttribute('aria-disabled') === 'true' || e.hasAttribute('data-disabled')]; }); })(); }"""
OPEN_JS = """e => { const b = e.matches('[aria-expanded]') ? e : e.querySelector('[aria-expanded]') || e.closest('[aria-expanded]');
  return !!b && b.getAttribute('aria-expanded') === 'true'; }"""
TYPES_JS = """e => { const b = e.matches('input,textarea') ? e : e.querySelector('input:not([type=hidden])');
  return !!b && !b.readOnly && !b.disabled && !['button', 'submit', 'checkbox', 'radio', 'hidden'].includes(b.type) && b.getAttribute('inputmode') !== 'none'; }"""
UNDER_JS = """e => { const r = e.getBoundingClientRect(), at = e.getRootNode().elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
  let box = e; for (let k = 0; box && k < 4; k++, box = box.parentElement) if (at && box.contains(at)) return k > 0 && !e.contains(at); return false; }"""  # its own shown value lies over it


def _called(opts: list, value: str) -> list[int]:
    """The options of that name: by all of the words that show, else by a name of its own or its first line."""
    months = lists_months([text for text, _, _ in opts])
    same = (lambda x, *_: _low(x) == _low(value)) if is_code(value, [text for text, _, _ in opts]) else lambda x, *m: same_option(x, value, *m)
    whole = [n for n, (text, _, _) in enumerate(opts) if same(text, months)]
    if len(whole) > 1 and len(just := [n for n in whole if _low(opts[n][0]) == _low(value)]) == 1:
        return just  # "Malaga" beside "M\u00e1laga"
    return whole or [n for n, (_, own, _) in enumerate(opts) if any(same(x) for x in own)]


NO_LIST = "no list opens there"
_WAITS = re.compile(r"(?:searching|loading|please wait|fetching)\W*", re.I)  # no option yet


def _begins(text: str, value: str) -> bool:
    return bool(re.match(re.escape(_low(value)) + r"(?![^\W_])", _low(text)))


def pick_option(frame: Any, loc: Any, value: str, wait: Callable[[int], None], stakes: Callable[[Any], str], begins: list[str] | None = None) -> str:
    """Chooses ``value`` in the list that ``loc`` opens. Returns "" or why it could not. ``begins``: the only option that begins
    with it will do ("Epping Underground Station" for "Epping"), and its name is put in there."""
    if not _low(value):
        return "no option was named"
    look = lambda how="": loc.evaluate(OPTIONS_JS, how)  # noqa: E731

    def shows(ms: int) -> list:
        end = time.monotonic() + ms / 1000
        while (not (opts := look()) or all(_WAITS.fullmatch(x[0]) for x in opts)) and time.monotonic() < end:
            wait(80)
        return opts

    if not loc.evaluate(OPEN_JS):
        look("before")
        drawn = loc
        for _ in range(4):  # the box itself may be a dot inside the control that is drawn
            shape = drawn.bounding_box(timeout=3000) or {"width": 0, "height": 0}
            if shape["width"] >= 12 and shape["height"] >= 8:
                break
            drawn = drawn.locator("xpath=..")
        drawn.scroll_into_view_if_needed(timeout=3000)
        drawn.click(timeout=5000, force=bool(drawn.evaluate(UNDER_JS)))
    types = loc.evaluate(TYPES_JS)
    opts = shows(500 if types else 1500)  # a box to type in often lists nothing before something is typed
    if not opts and not types:
        return NO_LIST
    seen: list[str] = [text for text, _, _ in opts if not _WAITS.fullmatch(text)]
    at: list[int] = _called(opts, value) if opts else []
    box, had = None, ""
    if not at:
        for typed in (False, True) if opts or not types else (True,):
            if typed:
                if at or not types:
                    break
                box = loc if loc.evaluate("e => e.matches('input,textarea')") else loc.locator("input:not([type=hidden])").first
                had = box.input_value(timeout=1000)
                box.fill(value, timeout=3000)
                # Poll adaptively for filtered options instead of sleeping blindly.
                end_type = time.monotonic() + 0.35
                while time.monotonic() < end_type:
                    wait(40)
                    cand = look()
                    if cand and not all(_WAITS.fullmatch(x[0]) for x in cand) and _called(cand, value):
                        opts = cand
                        break
                else:
                    opts = shows(2200)
                at = _called(opts, value) if opts else []
                if at:
                    seen += [text for text, _, _ in opts if text not in seen and not _WAITS.fullmatch(text)]
                    break
            else:
                opts = shows(400)
            look("top") and wait(80)
            end = time.monotonic() + ((2.5 if opts else 0.3) if typed else 8)
            more, same, since = True, [], time.monotonic()
            while True:
                opts = look()
                seen += [text for text, _, _ in opts if text not in seen and not _WAITS.fullmatch(text)]
                at = _called(opts, value)
                if at or time.monotonic() > end:
                    break
                if types and not typed:
                    break  # the name typed into it finds it sooner than the whole list read
                if typed:  # what it looks up may still be on its way
                    if (now := [text for text, _, _ in opts if _begins(text, value)]) != same:
                        same, since = now, time.monotonic()
                    elif now and begins is not None and time.monotonic() - since > 0.8:
                        break  # it has answered, with longer names
                    look("down")
                    wait(100)
                    continue
                if not more:
                    break
                names, more = look("find:" + value)
                seen += [text for text in dict.fromkeys(names) if text not in seen]
            if at:
                break
    if not at and begins is not None and len(part := {_low(x) for x in seen if _begins(x, value)}) == 1:
        at = [n for n, (text, _, _) in enumerate(opts) if _low(text) in part]
        if len(at) == 1:
            value = opts[at[0]][0]
            begins.append(value)
    why = ""
    if not at:
        part = [text for text in seen if _low(text).startswith(_low(value) + " ")]
        why = f"no option is called {value[:60]!r}" + ("; it offers: " + ", ".join(repr(x[:40]) for x in (part or seen)[:12]) if seen else "")
    elif len(at) > 1:
        why = f"{len(at)} options are called {value[:60]!r}"
    elif opts[at[0]][2]:
        why = f"the option {value[:60]!r} cannot be chosen"
    else:
        option = frame.locator(f'[data-compass-opt="{at[0]}"]').first
        if stake := stakes(option):
            why = f"choosing that would {stake}: open the list and click it"
        else:
            before = option.page.url
            for go in range(3):  # a list that draws only the rows in view draws them again when this one is moved into view
                moved = bool(option.evaluate("""e => {
                    const r = e.getBoundingClientRect();
                    const inView = r.width > 0 && r.height > 0 && r.top >= 0 && r.bottom <= innerHeight && r.left >= 0 && r.right <= innerWidth;
                    if (!inView) { e.scrollIntoView({block: 'nearest'}); return true; }
                    return false;
                }"""))
                if moved:
                    wait(40)
                    again = _called(look(), value)
                    if len(again) == 1:
                        option = frame.locator(f'[data-compass-opt="{again[0]}"]').first
                try:
                    option.click(timeout=1300 if go < 2 else 4000)
                    break
                except Exception as exc:  # noqa: BLE001
                    if "click action done" in str(exc):  # clicked; only the page it leads to is slow
                        with contextlib.suppress(Exception):
                            option.page.wait_for_url(lambda u: u != before, timeout=4500, wait_until="commit")
                        break
                    if "performing click" in str(exc) or go == 2 or len(_called(look(), value)) != 1:
                        raise  # it may have been clicked: never twice
            wait(60)
            return ""
    try:
        if box is not None:
            box.fill(had, timeout=1500)
        loc.press("Escape", timeout=800)
    except Exception:  # noqa: BLE001 - only to shut the list again
        pass
    return why
