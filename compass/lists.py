"""Picks an option in a list the page draws itself: a button or a box that opens a list, with no ``<select>`` behind it.

Opens the list, finds the one option of that name (scrolling the list, or typing the name into a box that filters it) and
clicks it. Nothing else is clicked, and an option whose name would send, buy or delete something is not chosen this way."""
from __future__ import annotations

import time
from typing import Any, Callable

from compass.actions import _PRELUDE, _low, same_option

# (el, mark) -> the options that show: [name, other names, off]. ``mark`` first notes the ones that stand on the page anyway.
OPTIONS_JS = "(el, how) => {" + _PRELUDE + r"""return (() => {
  const all = every('[role=option],[role=menuitemradio],[role=treeitem]').filter(vis);
  const plain = () => { const hit = every('li,[data-value],[class*="option" i],[class*="item" i]').filter(e => vis(e) && !['A', 'SELECT', 'OPTION'].includes(e.tagName) &&
    norm(e.innerText) && e.innerText.length <= 80 && !e.querySelector('a[href],input,button')); const set = new Set(hit); return hit.filter(e => ![...e.querySelectorAll('*')].some(x => set.has(x))); };
  if (how === 'before') { every('[data-compass-old]').forEach(e => e.removeAttribute('data-compass-old'));
    [...all, ...plain()].forEach(e => e.setAttribute('data-compass-old', '1')); return []; }
  every('[data-compass-opt]').forEach(e => e.removeAttribute('data-compass-opt'));
  const inner = el.matches('[aria-controls],[aria-owns]') ? el : el.querySelector('[aria-controls],[aria-owns]') || el;
  const ids = ((inner.getAttribute('aria-controls') || '') + ' ' + (inner.getAttribute('aria-owns') || '')).split(/\s+/).filter(Boolean);
  const own = ids.map(id => el.getRootNode().getElementById(id) || document.getElementById(id)).filter(Boolean);
  let opts = all.filter(e => own.some(o => o.contains(e))); if (!opts.length) opts = all.filter(e => !e.hasAttribute('data-compass-old'));
  if (!opts.length) { const box = el.closest('[role=combobox],[role=listbox]') || el; opts = all.filter(e => box.contains(e)); }
  const floats = e => { for (let b = e; b && b !== document.body; b = above(b)) if (/absolute|fixed/.test(getComputedStyle(b).position)) return true; return false; };
  if (!opts.length) opts = plain().filter(e => !e.hasAttribute('data-compass-old') && (el.contains(e) || floats(e)));  // no roles: what came up by the click
  if (how === 'down') { for (let b = opts[0]; b; b = above(b)) if (b.scrollHeight > b.clientHeight + 4 && /auto|scroll/.test(getComputedStyle(b).overflowY)) {
      const was = b.scrollTop; b.scrollTop = was + Math.max(40, b.clientHeight * 0.8); return b.scrollTop > was + 1; } return false; }
  if (how === 'top') { for (let b = opts[0]; b; b = above(b)) if (b.scrollHeight > b.clientHeight + 4 && /auto|scroll/.test(getComputedStyle(b).overflowY)) { b.scrollTop = 0; return true; } return false; }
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
    whole = [n for n, (text, _, _) in enumerate(opts) if same_option(text, value)]
    return whole or [n for n, (_, own, _) in enumerate(opts) if any(same_option(x, value) for x in own)]


def pick_option(frame: Any, loc: Any, value: str, wait: Callable[[int], None], stakes: Callable[[Any], str]) -> str:
    """Chooses ``value`` in the list that ``loc`` opens. Returns "" or why it could not."""
    if not _low(value):
        return "no option was named"
    look = lambda how="": loc.evaluate(OPTIONS_JS, how)  # noqa: E731

    def shows(ms: int) -> list:
        end = time.monotonic() + ms / 1000
        while not (opts := look()) and time.monotonic() < end:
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
    opts = shows(1500)
    types = loc.evaluate(TYPES_JS)
    if not opts and not types:
        return "no list opens there"
    seen: list[str] = []
    at: list[int] = []
    box, had = None, ""
    for typed in (False, True):
        if typed:
            if at or not types:
                break
            box = loc if loc.evaluate("e => e.matches('input,textarea')") else loc.locator("input:not([type=hidden])").first
            had = box.input_value(timeout=1000)
            box.fill(value, timeout=3000)
            wait(300)
        opts = shows(2500 if typed else 400)
        look("top") and wait(80)
        end = time.monotonic() + (2.5 if typed else 8)
        while True:
            opts = look()
            seen += [text for text, _, _ in opts if text not in seen]
            at = _called(opts, value)
            if at or time.monotonic() > end:
                break
            if types and not typed:
                break  # the name typed into it finds it sooner than the whole list read
            if not look("down") and not typed:
                break  # typed: what it looks up may still be on its way
            wait(100)
        if at:
            break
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
            option.click(timeout=4000)
            wait(120)
            return ""
    try:
        if box is not None:
            box.fill(had, timeout=1500)
        loc.press("Escape", timeout=800)
    except Exception:  # noqa: BLE001 - only to shut the list again
        pass
    return why
