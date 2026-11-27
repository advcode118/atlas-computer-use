# --- Atlas runtime helpers (inlined verbatim into generated scripts; no Atlas import needed) ---
import json
import re
import secrets
import sys  # noqa: F401
import threading
import time
import urllib.parse
import urllib.request

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"  # browser tier = plain Chrome UA, same as the CU harness

READ_JS = r"""([sel, attr, scope]) => {
  const root = scope ? document.querySelector(scope) : document;
  if (!root) return null;
  const el = root.querySelector(sel);
  if (!el) return null;
  if (attr === 'text') return (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
  if (attr === 'href') return el.href || el.getAttribute('href');
  if (attr === 'class') return el.className;
  return el.getAttribute(attr);
}"""

LIST_JS = r"""([itemSel, fields, limit]) => {
  const val = (el, attr) => !el ? null : attr === 'text' ? (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim()
    : attr === 'href' ? (el.href || el.getAttribute('href')) : attr === 'class' ? el.className : el.getAttribute(attr);
  return [...document.querySelectorAll(itemSel)].slice(0, limit).map((it) => {
    const o = {};
    for (const f of fields) { const el = f.rel ? it.querySelector(f.rel) : it; o[f.name] = val(el, f.attr); }
    return o;
  });
}"""

KV_JS = r"""([sel]) => {
  const t = document.querySelector(sel);
  if (!t) return null;
  const out = {};
  const txt = (e) => (e.innerText || e.textContent || '').replace(/\s+/g, ' ').trim();
  if (t.tagName === 'DL') { for (const dt of t.querySelectorAll(':scope > dt')) if (dt.nextElementSibling) out[txt(dt)] = txt(dt.nextElementSibling); return out; }
  for (const tr of t.querySelectorAll('tr')) {
    const th = tr.querySelector(':scope > th'), td = tr.querySelector(':scope > td');
    if (th && td && txt(th) && !(txt(th) in out)) out[txt(th)] = txt(td);
  }
  return out;
}"""

LINKS_JS = r"""([sel]) => [...document.querySelectorAll(sel)].map((a) => ({
  href: a.href, text: (a.innerText || a.textContent || '').replace(/\s+/g, ' ').trim(), title: a.getAttribute('title') || '' }))"""


def ev(page, js, arg=None):
    """page.evaluate that survives a navigation in flight (SPAs, submit redirects): settle, then retry once."""
    for attempt in range(3):
        try:
            return page.evaluate(js, arg) if arg is not None else page.evaluate(js)
        except Exception as e:  # noqa: BLE001
            if attempt == 2 or not re.search(r"context was destroyed|navigat|Target closed", str(e)):
                raise
            try:
                page.wait_for_load_state("domcontentloaded", timeout=10000)
            except Exception:
                pass
            page.wait_for_timeout(700)


def norm(s):
    return re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).strip()


def goto(page, url):
    if page.url.startswith("http") and not urllib.parse.urlparse(url).scheme:  # "/hamlet/" relative to the page
        url = urllib.parse.urljoin(page.url, url)
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
    except Exception as e:  # noqa: BLE001
        # A search box that navigates while typing (autocomplete) can still be loading when the script jumps
        # to a URL: let that navigation settle, then go where the script asked, once.
        if "interrupted by another navigation" not in str(e):
            raise
        try:
            page.wait_for_load_state("domcontentloaded", timeout=10000)
        except Exception:  # noqa: BLE001
            pass
        page.goto(url, wait_until="domcontentloaded", timeout=30000)


def expect_page(page, regexes, label, base_host=None):
    """Fail loudly (PAGE_MISMATCH) if navigation landed on a page the map doesn't expect: a staleness signal."""
    path = urllib.parse.urlparse(page.url)
    p = urllib.parse.unquote(path.path) or "/"
    if base_host and path.netloc.lower() != base_host.lower():
        p = "//" + path.netloc.lower() + p
    s = p + (("?" + path.query) if path.query else "")
    if regexes and not any(re.match(rx, s) for rx in regexes):
        raise RuntimeError(f"PAGE_MISMATCH: expected {label}, got {page.url}")


def read_field(page, selector, attr="text"):
    v = ev(page, READ_JS, [selector, attr, None])
    if v is None:
        raise RuntimeError(f"SELECTOR_MISSING: {selector}")
    return v


def read_list(page, item_selector, fields, limit=100):
    items = ev(page, LIST_JS, [item_selector, fields, limit])
    if not items:
        raise RuntimeError(f"SELECTOR_MISSING: list {item_selector}")
    return items


def read_kv(page, selector, key=None):
    kv = ev(page, KV_JS, [selector])
    if kv is None:
        raise RuntimeError(f"SELECTOR_MISSING: {selector}")
    if key is None:
        return kv
    k = norm(key)
    for name, v in kv.items():  # exact, then contains
        if norm(name) == k:
            return v
    for name, v in kv.items():
        if k and (k in norm(name) or norm(name) in k):
            return v
    raise RuntimeError(f"KEY_MISSING: {key!r} not in {list(kv)[:15]}")


def follow(page, link_sel, match, match_by="text", next_sel=None, max_pages=25):
    """Open the link in a link group whose text/title matches; page through `next_sel` if not on this page."""
    m = norm(match)
    for _ in range(max_pages):
        links = ev(page, LINKS_JS, [link_sel])
        best = None
        for a in links:  # exact match first (text or title), then prefix/contains
            for cand in (a["title"], a["text"]) if match_by == "title" else (a["text"], a["title"]):
                if cand and norm(cand) == m:
                    best = a
                    break
            if best:
                break
        if not best:
            for a in links:
                c = norm(a["title"] or a["text"]) + " | " + norm(a["text"])
                if m and m in c:
                    best = a
                    break
        if best:
            goto(page, best["href"])
            return best["href"]
        if not next_sel:
            break
        nxt = ev(page, LINKS_JS, [next_sel])
        if not nxt:
            break
        goto(page, nxt[0]["href"])
    raise RuntimeError(f"LINK_NOT_FOUND: {match!r} in {link_sel}")


def http_json(url, items_path=None, fields=None):
    """No-browser tier: call the JSON endpoint the map found under the page."""
    # Non-browser requests identify themselves honestly (no browser UA); add contact info via ATLAS_CONTACT.
    contact = __import__("os").environ.get("ATLAS_CONTACT", "")
    bot_ua = "atlas-prototype/0.1 (research" + (f"; contact: {contact}" if contact else "") + ")"
    req = urllib.request.Request(url, headers={"User-Agent": bot_ua, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.loads(r.read())
    items = data.get(items_path, []) if items_path else data
    if fields:
        items = [{k: it.get(v) for k, v in fields.items()} for it in items]
    return items


def search_form(page, input_selector, query):
    page.click(input_selector, timeout=10000)
    page.wait_for_timeout(400)  # some sites swap the input for a widget on focus
    page.keyboard.type(query, delay=20)
    page.keyboard.press("Enter")
    page.wait_for_load_state("domcontentloaded", timeout=20000)
    try:
        page.wait_for_load_state("networkidle", timeout=6000)  # SPA results render after the URL changes
    except Exception:
        pass


def _num(v):
    m = re.search(r"-?\d[\d,]*\.?\d*", str(v or ""))
    return float(m.group(0).replace(",", "")) if m else float("inf")


def answer(results, spec):
    """Pick the answer from step results: get | first | find | count | min_by | max_by | join."""
    v = results[spec.get("from", len(results) - 1)]
    op, field = spec.get("op", "get"), spec.get("field")
    if op == "count":
        return str(len(v))
    if op == "count_where":  # items whose match_field equals/contains `equals`
        want = norm(spec.get("equals"))
        return str(sum(1 for it in v if want and (norm(it.get(spec.get("match_field"))) == want or want in norm(it.get(spec.get("match_field"))).split())))
    if op == "sum":
        total = sum(_num(it.get(field)) for it in v if _num(it.get(field)) != float("inf"))
        return f"{total:.2f}".rstrip("0").rstrip(".") if total != int(total) else str(int(total))
    if op in ("min_by", "max_by"):
        by = spec.get("by") or field
        v = (min if op == "min_by" else max)(v, key=lambda it: _num(it.get(by)))
        return str(v.get(field) if field else v)
    if op == "find":  # the item whose `match_field` equals/contains `equals`
        want = norm(spec.get("equals"))
        mf = spec.get("match_field")
        hit = next((it for it in v if norm(it.get(mf)) == want), None) or next((it for it in v if want and want in norm(it.get(mf))), None)
        if hit is None:
            raise RuntimeError(f"NOT_FOUND: no item with {mf} = {spec.get('equals')!r}")
        v = hit
    if op == "first":
        v = v[0]
    if op == "join":
        return "; ".join(str(it.get(field) if field else it) for it in v)
    if isinstance(v, dict) and field:
        return str(v.get(field))
    return str(v)


FIND_JS = r"""([phrase, scope]) => {
  const want = phrase.toLowerCase().replace(/\s+/g, ' ').trim();
  const txt = (e) => (e.innerText || e.textContent || '').replace(/\s+/g, ' ').trim();
  const order = ['tr', 'li', 'dt', 'dd', 'p', 'h1', 'h2', 'h3', 'h4', 'td', 'th', 'pre', 'code', 'div', 'section'];
  const out = [];
  for (const tag of order) {
    for (const e of document.querySelectorAll(tag)) {
      const t = txt(e);
      if (t && t.length < 600 && t.toLowerCase().includes(want)) {
        let s = t;
        if (tag === 'dt' && e.nextElementSibling) s = t + ' : ' + txt(e.nextElementSibling);
        if (/^h[1-4]$/.test(tag) && e.nextElementSibling) s = t + ' : ' + txt(e.nextElementSibling).slice(0, 300);
        out.push(s);
        if (out.length >= 5) return out;
      }
    }
    if (out.length) return out;
  }
  return out;
}"""


def find_text(page, phrase):
    """Smallest block (table row, list item, definition, paragraph...) containing `phrase`. Returns the best one."""
    hits = ev(page, FIND_JS, [str(phrase), None])
    if not hits:
        raise RuntimeError(f"TEXT_NOT_FOUND: {phrase!r}")
    return hits[0]


def page_title(page):
    h = ev(page, "() => { const h = document.querySelector('h1'); return h ? (h.innerText || '').trim() : ''; }")
    return h or page.title()


def fill_form(page, fields, values=None, submit_sel=None):
    """fields: {key: {selector, type, options?, label}}; values: {key: value}. Writes happen only here, at run time.

    Also takes the short form the script writer is told about: fill_form(page, {selector: value}, submit_sel)."""
    if not isinstance(values, dict) and all(not isinstance(v, dict) for v in fields.values()):
        submit_sel = values if submit_sel is None else submit_sel
        fields, values = {s: {"selector": s, "type": "auto"} for s in fields}, dict(fields)
    for key, val in (values or {}).items():
        f = fields.get(key)
        if not f:
            raise RuntimeError(f"FIELD_UNKNOWN: {key!r}; known {list(fields)[:20]}")
        sel, typ = f["selector"], f.get("type", "text")
        loc = page.locator(sel).first
        if typ == "auto":  # short form: the selector's element decides (select / checkbox / radio / text)
            tag, kind = loc.evaluate("e => [e.tagName.toLowerCase(), (e.type || '').toLowerCase()]")
            typ = "select" if tag == "select" else kind if kind in ("checkbox", "radio") else "text"
        if typ == "select-one" or typ == "select":
            choose(page, sel, val)  # the enabled option with that text or value (skips disabled placeholders)
        elif typ in ("checkbox", "radio"):
            if str(val).lower() not in ("false", "0", "no", "off", ""):
                try:
                    loc.check(timeout=5000, force=True)
                except Exception:
                    loc.click(timeout=5000, force=True)
        else:
            loc.fill(str(val), timeout=8000)
    if submit_sel:
        page.locator(submit_sel).first.click(timeout=10000)
        try:
            page.wait_for_load_state("domcontentloaded", timeout=10000)
        except Exception:
            pass
        page.wait_for_timeout(800)
    return page.url


def _locator_first(loc, state=None):
    """The real Locator.first property, bypassing any instance attribute a script added."""
    prop = (state or {}).get("locator_first_property") or type(loc).first
    return prop.__get__(loc, type(loc))


def _trusted_commit_target(page, target, state=None):
    """Resolve only a selector or an unmodified Playwright locator belonging to this exact trusted page."""
    try:
        from playwright.sync_api import Locator, Page
    except Exception as e:  # noqa: BLE001 - without Playwright's real types no object can be trusted
        raise CommitBlockedError("invalid_commit_target", {"target_label": "commit", "guard_error": str(e)}) from e
    if type(page) is not Page:
        raise CommitBlockedError("invalid_commit_target", {"target_label": "commit"})
    if isinstance(target, str) and target.strip():
        locator = (state or {}).get("page_locator") or page.locator
        return _locator_first(locator(target), state)
    if type(target) is Locator:
        try:
            impl_page = getattr(getattr(getattr(target, "_impl_obj", None), "_frame", None), "page", None)
            if target.page is page and impl_page is getattr(page, "_impl_obj", None):
                return _locator_first(target, state)
        except Exception as e:  # noqa: BLE001 - a locator that cannot prove its page is not trusted
            raise CommitBlockedError("invalid_commit_target", {"target_label": "commit", "guard_error": str(e)}) from e
    raise CommitBlockedError("invalid_commit_target", {"target_label": "commit"})


def commit_with_approval(page, target, timeout=10000):
    """Request one irreversible commit control (or form), failing closed before any click or submit.

    The precheck is deliberately label-independent: even a neutral "Finish" control is computed, compared with the
    exact state-bound approval and never activated when the approval is absent, spent or mismatched. Target objects
    are never evaluated: a script-supplied object must never see the release key or forge commit state."""
    state = _commit_state_for(page)
    try:
        loc = _trusted_commit_target(page, target, state)
    except CommitBlockedError as e:
        _record_commit_blocked(state, e.payload, e.reason)
        raise
    handle = None
    evaluate = (state or {}).get("page_evaluate") or page.evaluate
    try:
        try:
            element_handle = (state or {}).get("locator_element_handle") or type(loc).element_handle
            handle = element_handle(loc, timeout=timeout)
            payload = (evaluate("e => window.__atlasCommitState ? window.__atlasCommitState(e) : null", handle)
                       if handle is not None else None)
        except Exception as e:  # noqa: BLE001 - a disappearing/changing control is not committable
            payload = {"target_label": "commit", "guard_error": f"{type(e).__name__}: {e}"}
        if state is None or not isinstance(payload, dict) or not payload.get("page_state_sha"):
            if state is not None and isinstance(payload, dict):
                _record_commit_blocked(state, payload, "approval_unavailable")
            raise CommitBlockedError("approval_unavailable", payload if isinstance(payload, dict) else {})

        decision = _commit_decision(state, payload, consume=False)
        if not decision["allow"]:
            _record_commit_blocked(state, payload, decision["reason"])
            raise CommitBlockedError(decision["reason"], payload)

        # Consume the single approval in Python before activation. This is what makes the helper fail closed even for
        # labels the browser event guard does not classify as commits: there is no unspent approval left to reuse.
        decision = _commit_decision(state, payload, consume=True)
        if not decision["allow"]:
            _record_commit_blocked(state, payload, decision["reason"])
            raise CommitBlockedError(decision["reason"], payload)
        armed = False
        with __import__("contextlib").suppress(Exception):
            armed = bool(evaluate(
                "(args) => !!(window.__atlasCommitRelease && "
                "window.__atlasCommitRelease(args[0], args[1], args[2]))",
                [handle, state.get("release_key"), payload]))
        if not armed:
            _record_commit_blocked(state, payload, "approval_unavailable")
            raise CommitBlockedError("approval_unavailable", payload)

        tag = evaluate("e => e.tagName.toLowerCase()", handle)
        if tag == "form":
            evaluate("f => f.requestSubmit()", handle)
        else:
            click = (state or {}).get("element_handle_click") or type(handle).click
            click(handle, timeout=timeout)
        try:
            page.wait_for_load_state("domcontentloaded", timeout=5000)
        except Exception:
            pass
        return page.url
    finally:
        if handle is not None:
            with __import__("contextlib").suppress(Exception):
                handle.dispose()


# --- Widgets that are not plain inputs (general: datepickers, typeaheads, selects with placeholder options) ---
CHOOSE_JS = r"""(s, want) => {
  if (!s || s.tagName !== 'SELECT') return {error: 'not a <select>'};
  const norm = (x) => (x || '').replace(/\s+/g, ' ').trim().toLowerCase();
  const w = norm(want);
  const opts = [...s.options];
  const ok = (o) => !o.disabled && !o.hidden;
  const hit = opts.find((o) => ok(o) && norm(o.text) === w) || opts.find((o) => ok(o) && norm(o.value) === w);
  if (!hit) return {error: 'no enabled option ' + JSON.stringify(want) + '; enabled: ' +
    JSON.stringify(opts.filter(ok).map((o) => o.text.trim()).slice(0, 30))};
  return {index: hit.index, text: hit.text.trim()};
}"""


def choose(page, select_sel, label):
    """Select the ENABLED option whose text (or value) is `label`. A disabled, hidden placeholder option that shows
    the same text (e.g. a pre-filled '19' in an hours box) is skipped; select_option(label=) can hit it.
    `select_sel` may be any Playwright selector."""
    loc = page.locator(select_sel).first
    r = loc.evaluate(CHOOSE_JS, str(label), timeout=8000)
    if r.get("error"):
        raise RuntimeError(f"CHOOSE: {select_sel}: " + r["error"])
    loc.select_option(index=r["index"], timeout=8000)
    return r["text"]


# Suggestions live in the popup the input points to (aria-controls/owns/list), else near the input, else in a
# popup-like container elsewhere in the page (portaled menus) -- never in arbitrary page links.
SUGGEST_JS = r"""(inp, [text, nth, click, wide]) => {
  if (!inp) return null;
  const vis = (e) => { const r = e.getBoundingClientRect(); const cs = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none'; };
  const norm = (x) => (x || '').replace(/\s+/g, ' ').trim().toLowerCase();
  const ids = (inp.getAttribute('aria-controls') || inp.getAttribute('aria-owns') || inp.getAttribute('list') || '').trim();
  let roots = ids ? ids.split(/\s+/).map((id) => document.getElementById(id)).filter(Boolean) : [];
  if (!ids) {
    let p = inp.parentElement;
    for (let i = 0; i < 3 && p && p !== document.body; i++, p = p.parentElement) roots.push(p);
    if (wide) roots.push(...document.querySelectorAll('[role=listbox], [role=menu], [class*=autocomplete], [class*=suggest], [class*=typeahead], [class*=popover], [id*=autocomplete], [id*=suggest]'));
  }
  const t = norm(text);
  for (const root of roots) {
    const items = [...root.querySelectorAll('[role=option], li, a, button, [class*=item], [class*=option], [class*=suggest], [class*=result]')]
      .filter((e) => e !== inp && !e.contains(inp) && vis(e) && norm(e.innerText) && norm(e.innerText).length < 160);
    const leaf = items.filter((e) => !items.some((o) => o !== e && e.contains(o)));
    const hit = leaf.filter((e) => norm(e.innerText).includes(t));
    if (hit.length > nth) {
      if (!click) return hit.slice(0, 20).map((e) => norm(e.innerText));
      hit[nth].scrollIntoView({block: 'center'}); hit[nth].click(); return norm(hit[nth].innerText);
    }
  }
  return null;
}"""


def type_and_pick(page, input_sel, text, pick=None, nth=0, wait_ms=6000):
    """Typeahead/autocomplete: type `text`, wait for suggestions, click the nth visible suggestion containing `pick`
    (default: `text`). Returns the clicked suggestion's text. Raises if nothing matching appears."""
    loc = page.locator(input_sel).first
    loc.click(timeout=10000)
    loc.fill("", timeout=8000)
    loc.press_sequentially(str(text), delay=60, timeout=15000)
    want, nth = str(pick if pick is not None else text), int(nth)
    start = time.time()
    while time.time() - start < wait_ms / 1000:
        wide = time.time() - start > wait_ms / 2000  # portaled popups only after the near ones had time to appear
        if loc.evaluate(SUGGEST_JS, [want, nth, False, wide], timeout=5000):
            break
        page.wait_for_timeout(250)
    got = loc.evaluate(SUGGEST_JS, [want, nth, True, True], timeout=5000)
    if not got:
        raise RuntimeError(f"TYPEAHEAD: no suggestion containing {want!r} appeared under {input_sel}")
    page.wait_for_timeout(500)
    return got


MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
          "november", "december"]


def parse_date(text):
    """'2026-12-04', '04/12/2026' (day first), '4 December 2026', 'December 4, 2026', '4 Dec. 2026' -> (y, m, d)."""
    from datetime import date

    s = str(text).strip().lower().replace(",", " ")
    out = None
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        out = int(m.group(1)), int(m.group(2)), int(m.group(3))
    m = m or re.fullmatch(r"(\d{1,2})[/.](\d{1,2})[/.](\d{4})", s)
    if m and not out:
        out = int(m.group(3)), int(m.group(2)), int(m.group(1))
    if not out:
        words = [w.rstrip(".") for w in s.split()]
        mon = next((i + 1 for w in words for i, name in enumerate(MONTHS)
                    if len(w) >= 3 and w.isalpha() and name.startswith(w)), None)
        nums = [int(re.sub(r"(st|nd|rd|th)$", "", w)) for w in words if re.fullmatch(r"\d{1,4}(st|nd|rd|th)?", w)]
        year = next((n for n in nums if n > 31), None)
        day = next((n for n in nums if n <= 31), None)
        if mon and year and day:
            out = year, mon, day
    if out:
        try:
            date(*out)
            return out
        except ValueError:
            pass
    raise RuntimeError(f"DATE: cannot read a date from {text!r} (use YYYY-MM-DD or '4 December 2026')")


CAL_JS = r"""(inp, [y, m, d]) => {
  const MONTHS = ['january','february','march','april','may','june','july','august','september','october','november','december'];
  const vis = (e) => { const r = e.getBoundingClientRect(); const cs = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none'; };
  const norm = (x) => (x || '').replace(/\s+/g, ' ').trim().toLowerCase();
  const OFF = /(^|[\s_-])(disabled|unavailable|blocked|past)([\s_-]|$)/i;
  const off1 = (e) => OFF.test(typeof e.className === 'string' ? e.className : '') ||
    e.getAttribute('aria-disabled') === 'true' || e.hasAttribute('disabled');
  const OUT = /(^|[\s_-])(other-month|outside|adjacent|prev-month|next-month|old|new)([\s_-]|$)/i;
  const wraps = (e) => [e, e.closest('button, a'), e.closest('td, [role=gridcell]')].filter(Boolean);
  const off = (e) => wraps(e).some(off1);
  const outside = (e) => wraps(e).some((w) => OUT.test(typeof w.className === 'string' ? w.className : ''));
  const cells = (root) => [...root.querySelectorAll('td, span, button, div, a, [role=gridcell]')]
    .filter((e) => vis(e) && /^\d{1,2}$/.test(norm(e.innerText)) && +norm(e.innerText) >= 1 && +norm(e.innerText) <= 31
      && ![...e.children].some((c) => /^\d{1,2}$/.test(norm(c.innerText))));
  // the smallest visible container that holds one month of day cells; the one nearest the input wins ties
  const ir = inp ? inp.getBoundingClientRect() : null;
  const dist = (c) => { if (!ir) return 0; const r = c.getBoundingClientRect();
    return Math.abs(r.top - ir.bottom) + Math.abs(r.left - ir.left); };
  // month + year of a grid: its header's month <select>s if any, else the first month name and year in reading order
  const MRX = /\b(january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sept|sep|oct|nov|dec)\b/;
  const monthOf = (t) => { const mm = t.match(MRX); return mm ? MONTHS.findIndex((n) => n.startsWith(mm[1].slice(0, 3))) : -1; };
  const headOf = (grid) => {
    let box = grid;
    for (let i = 0; i < 4 && box; i++, box = box.parentElement) {
      // selected texts of header <select>s first (their innerText lists every option), then the visible text
      const sels = [...box.querySelectorAll('select')].filter(vis);
      const t = (sels.map((s) => norm((s.options[s.selectedIndex] || {}).text)).join(' ') + ' ' +
        norm(box.innerText).slice(0, 300)).trim();
      const mi = monthOf(t);
      const yi = (t.match(/\b(20\d\d|19\d\d)\b/) || [])[1];
      if (mi >= 0 && yi) return {m: mi + 1, y: +yi, box};
    }
    return null;
  };
  const grids = [];
  for (const c of document.querySelectorAll('div, table, tbody, section, [role=dialog], [role=grid]')) {
    if (!vis(c)) continue;
    const n = cells(c).length;
    if (n < 28 || n > 45) continue;
    if (grids.some((g) => c.contains(g.c))) continue;  // keep the smallest containers only
    for (let i = grids.length - 1; i >= 0; i--) if (grids[i].c.contains(c)) grids.splice(i, 1);
    grids.push({c, d: dist(c)});
  }
  if (!grids.length) return {error: 'no calendar with day cells is visible (open it by clicking the date input first)'};
  for (const g of grids) g.head = headOf(g.c);
  const known = grids.filter((g) => g.head);
  if (!known.length) return {error: 'cannot read the calendar month/year'};
  // the grid showing the wanted month (2-month views), else the one nearest the input
  const pick = known.find((g) => g.head.y === y && g.head.m === m) || known.sort((a, b) => a.d - b.d)[0];
  const cal = pick.c, head = pick.head;
  const cur = head.y * 12 + head.m, want = y * 12 + m;
  if (cur !== want) {
    const isNext = (e) => /next|forward|→|›|>|»/i.test((e.getAttribute('aria-label') || '') + ' ' + (typeof e.className === 'string' ? e.className : '') + ' ' + norm(e.innerText).slice(0, 3)) && !(e.innerText || '').match(/\d/);
    const isPrev = (e) => /prev|back|←|‹|<|«/i.test((e.getAttribute('aria-label') || '') + ' ' + (typeof e.className === 'string' ? e.className : '') + ' ' + norm(e.innerText).slice(0, 3)) && !(e.innerText || '').match(/\d/);
    const dir = want > cur ? isNext : isPrev;
    // the control for this direction: in the grid's header box, else up to 3 levels out (2-month views)
    let ctl = [], nb = head.box;
    for (let i = 0; i < 4 && nb && !ctl.length; i++, nb = nb.parentElement)
      ctl = [...nb.querySelectorAll('button, a, span, div, [role=button]')].filter(vis).filter(dir);  // a disabled control stops the walk (no paging past it)
    const b = ctl.filter((e) => !off(e)).sort((a, c) => a.innerText.length - c.innerText.length)[0];
    if (!b) return {error: 'no ' + (want > cur ? 'next' : 'previous') + ' month control'};
    b.click();
    return {moved: want > cur ? 1 : -1};
  }
  const day = cells(cal).filter((e) => +norm(e.innerText) === d && !outside(e));
  if (!day.length) return {error: 'day ' + d + ' not in the calendar'};
  if (off(day[0])) return {error: 'day ' + d + ' is disabled in the calendar (not bookable/selectable)'};
  day[0].click();
  return {picked: [y, m, d]};
}"""


def pick_date(page, input_sel, date_text, max_months=24):
    """Datepicker behind a read-only input: click the input, page the visible calendar to the month, click the day.
    `date_text` as in parse_date. Raises if the day is disabled. Returns the input's value afterwards."""
    y, m, d = parse_date(date_text)
    loc = page.locator(input_sel).first
    loc.click(timeout=10000)
    page.wait_for_timeout(400)
    for _ in range(max_months + 1):
        r = loc.evaluate(CAL_JS, [y, m, d], timeout=8000)
        if r.get("error"):
            raise RuntimeError("DATEPICKER: " + r["error"])
        if r.get("picked"):
            page.wait_for_timeout(400)
            return loc.input_value(timeout=5000)
        page.wait_for_timeout(300)
    raise RuntimeError("DATEPICKER: month not reached")


# --- Confined file download (GET only, public hosts only, size cap, per-run sandbox dir) ---
_DL_STATE = {"dir": None, "records": []}
DOWNLOAD_MAX_BYTES = 25 * 1024 * 1024
DOWNLOAD_TIMEOUT_S = 30
DOWNLOAD_MAX_REDIRECTS = 5
DOWNLOAD_MAX_FILES = 5
MAGIC = [(b"%PDF-", "pdf"), (b"PK\x03\x04", "zip"), (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "ole"),
         (b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpg"), (b"GIF8", "gif")]
ZIP_KINDS = {"docx", "xlsx", "pptx", "odt", "ods", "odp", "epub", "zip"}
OLE_KINDS = {"doc", "xls", "ppt", "msg"}


def _public_ip(addr):
    """Public addresses only. ATLAS_DOWNLOAD_EGRESS_NETS (operator setting, e.g. '198.18.0.0/15') adds networks for a
    sandbox whose resolver answers every name with a fake egress-proxy address; loopback, private ranges and
    link-local/metadata addresses can never be added."""
    import ipaddress
    import os
    ip = ipaddress.ip_address(str(addr).split("%")[0])
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified:
        raise RuntimeError(f"DOWNLOAD_BLOCKED: non-public address {ip}")
    if ip.is_global:
        return
    never = [ipaddress.ip_network(x) for x in ("0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
                                                "169.254.0.0/16", "172.16.0.0/12", "192.168.0.0/16")]
    for net in filter(None, (x.strip() for x in os.environ.get("ATLAS_DOWNLOAD_EGRESS_NETS", "").split(","))):
        try:
            n = ipaddress.ip_network(net, strict=False)
        except ValueError:
            raise RuntimeError(f"DOWNLOAD_BLOCKED: bad ATLAS_DOWNLOAD_EGRESS_NETS entry {net!r}")
        if n.version == 4 == ip.version and ip in n and not any(n.overlaps(x) for x in never):
            return
    raise RuntimeError(f"DOWNLOAD_BLOCKED: non-public address {ip}")


def _resolve_public(host, port=None):
    """Resolve once; every address must be public (blocks loopback, private, link-local, metadata IPs)."""
    import socket
    if not host:
        raise RuntimeError("DOWNLOAD_BLOCKED: no host")
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as e:
        raise RuntimeError(f"DOWNLOAD_BLOCKED: {host} does not resolve ({e})")
    for info in infos:
        _public_ip(info[4][0])
    return infos


def _peer_check(conn_cls):
    """A connection class that resolves the host ONCE, checks every address, and connects to a checked address, so
    no packet goes to a non-public address even if DNS answers differently the second time (rebinding). TLS still
    verifies the certificate against the host name."""
    import socket

    class Checked(conn_cls):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self._create_connection = self._checked_connection

        def _checked_connection(self, address, timeout=None, source_address=None):
            err = None
            for fam, typ, proto, _, sa in _resolve_public(address[0], address[1]):
                sock = socket.socket(fam, typ, proto)
                try:
                    if timeout is not None:
                        sock.settimeout(timeout)
                    sock.connect(sa)
                    _public_ip(sock.getpeername()[0])
                    return sock
                except OSError as e:
                    err = e
                    sock.close()
                except BaseException:
                    sock.close()
                    raise
            raise err or OSError(f"cannot connect to {address[0]}")
    return Checked


class _CheckedHTTP(urllib.request.HTTPHandler):
    def http_open(self, req):
        import http.client
        return self.do_open(_peer_check(http.client.HTTPConnection), req)


class _CheckedHTTPS(urllib.request.HTTPSHandler):
    def https_open(self, req):
        import http.client
        return self.do_open(_peer_check(http.client.HTTPSConnection), req, context=self._context)


def _check_url(url):
    p = urllib.parse.urlsplit(url)
    if p.scheme not in ("http", "https"):
        raise RuntimeError(f"DOWNLOAD_BLOCKED: scheme {p.scheme!r}")
    if p.username or p.password:
        raise RuntimeError("DOWNLOAD_BLOCKED: credentials in URL")
    if not p.hostname:
        raise RuntimeError("DOWNLOAD_BLOCKED: no host")
    return p


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    max_redirections = DOWNLOAD_MAX_REDIRECTS

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_url(newurl)  # each hop is then resolved and checked by its connection handler
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _safe_name(name):
    name = urllib.parse.unquote(str(name or "")).replace("\\", "/").split("/")[-1]
    name = re.sub(r"[^A-Za-z0-9._ -]+", "_", name).strip(" .")[:120]
    return name or "download"


def _sniff(head, ext, ctype):
    kind = next((k for sig, k in MAGIC if head.startswith(sig)), None)
    if kind == "zip" and ext in ZIP_KINDS:
        return ext
    if kind == "ole" and ext in OLE_KINDS:
        return ext
    if kind:
        return kind
    if ctype.startswith("text/") or ctype in ("application/json", "application/csv"):
        try:
            head.decode("utf-8")
        except UnicodeDecodeError as e:
            if e.reason != "unexpected end of data" or e.start < len(head) - 3:  # only a cut last character is fine
                return "unknown"
        return ext if ext in ("csv", "txt", "json", "tsv", "md") else ctype.split("/")[-1]
    return "unknown"


def download_file(page, link, max_bytes=None):
    """Download the document a link ON THE CURRENT PAGE points to (an <a href>, e.g. a PDF on an assets/CDN host).
    GET only; public http(s) hosts only (every redirect hop is checked); at most 25 MB; into a per-run sandbox
    directory that Atlas deletes after the run. Returns metadata read from the bytes and headers:
    {filename, extension, file_type (from magic bytes), content_type, size_bytes, sha256, url, final_url}.
    Atlas grounds these values against its own record of the download, not against the page."""
    import hashlib
    import os
    import tempfile
    if not isinstance(link, str):
        raise RuntimeError("DOWNLOAD_BLOCKED: pass the link's selector (a string), e.g. \"a:has-text('PDF')\"")
    if len(_DL_STATE["records"]) >= DOWNLOAD_MAX_FILES:
        raise RuntimeError(f"DOWNLOAD_BLOCKED: at most {DOWNLOAD_MAX_FILES} downloads per run")
    loc = page.locator(link).first
    info = loc.evaluate("e => ({tag: e.tagName.toLowerCase(), href: e.href || ''})", timeout=10000)
    if info.get("tag") not in ("a", "area") or not info.get("href"):
        raise RuntimeError("DOWNLOAD_BLOCKED: download_file needs an <a href> element on the current page")
    url = info["href"]
    _check_url(url)
    cap = min(int(max_bytes or DOWNLOAD_MAX_BYTES), DOWNLOAD_MAX_BYTES)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _SafeRedirect(), _CheckedHTTP(),
                                         _CheckedHTTPS())
    ref = urllib.parse.urlsplit(page.url)
    hdrs = {"User-Agent": UA}
    if ref.scheme in ("http", "https") and ref.netloc:
        hdrs["Referer"] = f"{ref.scheme}://{ref.netloc}/"
    req = urllib.request.Request(url, method="GET", headers=hdrs)
    deadline = time.monotonic() + DOWNLOAD_TIMEOUT_S
    with opener.open(req, timeout=DOWNLOAD_TIMEOUT_S) as resp:
        final_url = resp.geturl()
        status = getattr(resp, "status", 200)
        if status != 200:
            raise RuntimeError(f"DOWNLOAD: HTTP {status}")
        clen = resp.length  # Content-Length is ignored by HTTPResponse for chunked transfers
        if clen is not None and clen > cap:
            raise RuntimeError(f"DOWNLOAD_BLOCKED: {clen} bytes is over the {cap}-byte cap")
        ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        cd = resp.headers.get("Content-Disposition") or ""
        m = re.search(r"filename\*\s*=\s*[^']*'[^']*'([^;]+)", cd) or re.search(r'filename\s*=\s*"?([^";]+)"?', cd)
        name = _safe_name(m.group(1) if m else urllib.parse.urlsplit(final_url).path)
        if not _DL_STATE["dir"]:
            _DL_STATE["dir"] = tempfile.mkdtemp(prefix="atlas-dl-")
        root = os.path.realpath(_DL_STATE["dir"])
        dest = os.path.realpath(os.path.join(root, f"{len(_DL_STATE['records'])}_{name}"))
        if os.path.dirname(dest) != root:
            raise RuntimeError("DOWNLOAD_BLOCKED: path escapes the sandbox")
        h, size, head = hashlib.sha256(), 0, b""
        try:
            with open(dest, "wb") as f:
                while True:
                    chunk = resp.read(65536)
                    if time.monotonic() > deadline:
                        raise RuntimeError(f"DOWNLOAD_BLOCKED: took over {DOWNLOAD_TIMEOUT_S}s")
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > cap:
                        raise RuntimeError(f"DOWNLOAD_BLOCKED: over the {cap}-byte cap")
                    if len(head) < 64:
                        head = (head + chunk)[:64]
                    h.update(chunk)
                    f.write(chunk)
                if clen is not None and size != clen:
                    raise RuntimeError(f"DOWNLOAD: incomplete response ({size} of {clen} bytes)")
        except BaseException:
            if os.path.exists(dest):
                os.remove(dest)
            raise
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    rec = {"filename": name, "extension": ext, "file_type": _sniff(head, ext, ctype), "content_type": ctype,
           "size_bytes": size, "sha256": h.hexdigest(), "url": url, "final_url": final_url}
    _DL_STATE["records"].append(dict(rec))
    return dict(rec)


def _dl_finish():
    """Run end: delete the sandbox dir, hand back the download records (Atlas's grounding evidence)."""
    import shutil
    recs = [dict(r) for r in _DL_STATE["records"]]
    if _DL_STATE["dir"]:
        shutil.rmtree(_DL_STATE["dir"], ignore_errors=True)
    _DL_STATE["dir"], _DL_STATE["records"] = None, []
    return recs


# Only when the returned answer is not in the 200,000-char read: the whole-body text around its first occurrence
# (whitespace folded, verbatim otherwise), for Atlas's own grounding on long pages. A few KB, never the whole page.
ANSWER_AROUND_JS = r"""(ans) => {
  const root = document.querySelector("main") || document.body;
  const flat = (root ? (root.innerText || root.textContent || "") : "").replace(/\s+/g, " ");
  const i = flat.toLowerCase().indexOf(ans.replace(/\s+/g, " ").trim().toLowerCase());
  return i < 0 ? "" : flat.slice(Math.max(0, i - 3000), i + ans.length + 3000);
}"""


PAGE_TEXT_JS = r"""() => {
  const root = document.querySelector("main") || document.body;
  const raw = root ? (root.innerText || root.textContent || "") : "";
  return {
    text: raw.slice(0, 200000),
    headings: Array.from(document.querySelectorAll("h1, h2, h3, h4, h5, h6")).slice(0, 400).map((node) => {
      return (node.innerText || node.textContent || "").replace(/\s+/g, " ").trim().slice(0, 160);
    }).filter(Boolean)
  };
}"""


BLOCK_TYPES = {"image", "media", "font"}  # never needed to read a page; CSS stays (innerText depends on it)


def main(run):
    from playwright.sync_api import sync_playwright
    t0 = time.perf_counter()
    try:
        approval_payload = _approval_from_stdin()
    except RuntimeError as e:
        out = {"answer": None, "error": str(e), "final_url": "about:blank", "final_text": "",
               "run_s": round(time.perf_counter() - t0, 2)}
        print("ATLAS_RESULT " + json.dumps(out))
        return
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        out = run_in_browser(browser, run, _approval_payload=approval_payload)
        browser.close()
    out["run_s"] = round(time.perf_counter() - t0, 2)
    print("ATLAS_RESULT " + json.dumps(out))


# Runtime safety net (every run, incl. 0-call replays): a click on, or a form submit by, a control whose label
# confirms a booking/order/payment, transfers or deletes something, or otherwise commits is cancelled before the
# page sees it. An explicitly approved token can release exactly one identical action; anything else fails the run.
class ApprovalToken:
    """One explicit user approval for exactly one irreversible action, bound to the page state that was shown.
    The token is spent when it is handed to a runtime; it is never written into scripts, indexes or replay rows."""

    def __init__(self, action_kind: str, target_label: str, url: str, page_state_sha: str,
                 target_identity: str = "", form_action: str = "", form_method: str = ""):
        vals = [action_kind, target_label, url, page_state_sha]
        if not all(isinstance(v, str) and v.strip() for v in vals):
            raise ValueError("approval fields must be non-empty strings")
        if not all(isinstance(v, str) for v in (target_identity, form_action, form_method)):
            raise ValueError("approval identity fields must be strings")
        if not re.fullmatch(r"[0-9a-f]{64}", page_state_sha):
            raise ValueError("page_state_sha must be a lowercase SHA-256 hex digest")
        self.action_kind = action_kind
        self.target_label = target_label
        self.url = url
        self.page_state_sha = page_state_sha
        self.target_identity = target_identity
        self.form_action = form_action
        self.form_method = form_method
        self.token_id = secrets.token_hex(16)
        self._used = False
        self._lock = threading.Lock()

    @property
    def used(self) -> bool:
        return self._used

    def claim(self) -> bool:
        """Atomically spend this token. False means it was already handed to a runtime."""
        with self._lock:
            if self._used:
                return False
            self._used = True
            return True

    def payload(self) -> dict:
        return {"action_kind": self.action_kind, "target_label": self.target_label, "url": self.url,
                "page_state_sha": self.page_state_sha, "target_identity": self.target_identity,
                "form_action": self.form_action, "form_method": self.form_method, "token_id": self.token_id}


_APPROVAL_LEDGER_LOCAL = {}
_APPROVAL_LEDGER_LOCK = threading.Lock()


def _approval_ledger_connect():
    """Open the small persistent approval registry, creating it with owner-only permissions when needed."""
    os = __import__("os")
    pathlib = __import__("pathlib")
    sqlite3 = __import__("sqlite3")
    root = pathlib.Path(os.environ.get("ATLAS_APPROVAL_LEDGER_DIR")
                        or pathlib.Path.home() / ".cu-optimisation" / "spent-approvals")
    root.mkdir(parents=True, exist_ok=True)
    with __import__("contextlib").suppress(OSError):
        os.chmod(root, 0o700)
    path = root / "approvals.sqlite3"
    conn = sqlite3.connect(str(path), timeout=10, isolation_level=None)
    conn.execute("PRAGMA busy_timeout = 10000")
    conn.execute("CREATE TABLE IF NOT EXISTS spent_approvals ("
                 "token_id TEXT PRIMARY KEY, nonce_sha TEXT NOT NULL, state TEXT NOT NULL, "
                 "created REAL NOT NULL, activated REAL)")
    with __import__("contextlib").suppress(OSError):
        os.chmod(path, 0o600)
    return conn


def _approval_ledger_issue(token_id: str, nonce: str) -> bool:
    """Atomically issue a token transport once, across object copies, threads and cold processes."""
    sqlite3 = __import__("sqlite3")
    digest = __import__("hashlib").sha256(nonce.encode()).hexdigest()
    with _APPROVAL_LEDGER_LOCK:
        if token_id in _APPROVAL_LEDGER_LOCAL:
            return False
        conn = _approval_ledger_connect()
        try:
            try:
                conn.execute("INSERT INTO spent_approvals(token_id, nonce_sha, state, created) VALUES (?, ?, 'issued', ?)",
                             (token_id, digest, time.time()))
            except sqlite3.IntegrityError:
                return False
        finally:
            conn.close()
        _APPROVAL_LEDGER_LOCAL[token_id] = "issued"
        return True


def _approval_ledger_activate(token_id: str, nonce: str) -> bool:
    """Atomically turn the one issued transport into the one live runtime using it."""
    digest = __import__("hashlib").sha256(nonce.encode()).hexdigest()
    with _APPROVAL_LEDGER_LOCK:
        if _APPROVAL_LEDGER_LOCAL.get(token_id) == "active":
            return False
        conn = _approval_ledger_connect()
        try:
            cur = conn.execute("UPDATE spent_approvals SET state = 'active', activated = ? "
                               "WHERE token_id = ? AND nonce_sha = ? AND state = 'issued'",
                               (time.time(), token_id, digest))
            ok = cur.rowcount == 1
        finally:
            conn.close()
        if ok:
            _APPROVAL_LEDGER_LOCAL[token_id] = "active"
        return ok


def approve_commit(pending_approval: dict) -> ApprovalToken:
    """Turn a run's structured pending_approval into the single-use token a runtime can be given explicitly."""
    if not isinstance(pending_approval, dict):
        raise TypeError("approve_commit expects the pending_approval dict returned by a blocked run")
    missing = [k for k in ("action_kind", "target_label", "url", "page_state_sha")
               if k not in pending_approval]
    if missing:
        raise ValueError(f"pending_approval is missing {missing}")
    extra = {k: str(pending_approval.get(k) or "") for k in ("target_identity", "form_action", "form_method")}
    return ApprovalToken(*(pending_approval[k] for k in ("action_kind", "target_label", "url", "page_state_sha")), **extra)


def _approval_transport(approval) -> str:
    """Serialize an explicit ApprovalToken for one private script-process handoff, spending it atomically."""
    if not isinstance(approval, ApprovalToken):
        raise RuntimeError("APPROVAL_INVALID: pass the ApprovalToken returned by approve_commit(pending_approval)")
    if not approval.claim():
        raise RuntimeError("APPROVAL_TOKEN_USED: this approval has already been handed to a runtime")
    nonce = secrets.token_hex(32)
    if not _approval_ledger_issue(approval.token_id, nonce):
        raise RuntimeError("APPROVAL_TOKEN_USED: this approval token_id has already been handed to a runtime")
    data = approval.payload()
    data["transport"] = "atlas-approval-v1"
    data["transport_nonce"] = nonce
    return json.dumps(data, separators=(",", ":"))


def _validate_approval_payload(data) -> dict:
    """Shape-check one approval payload. Validation is schema/binding validation, not authority to reuse it."""
    try:
        if not isinstance(data, dict):
            raise ValueError("not an object")
        got = {k: data[k] for k in ("action_kind", "target_label", "url", "page_state_sha", "token_id")}
        for k in ("target_identity", "form_action", "form_method"):
            got[k] = data.get(k) or ""
        got["transport_nonce"] = data.get("transport_nonce") or ""
        if not all(isinstance(v, str) and v.strip() for v in
                   (got["action_kind"], got["target_label"], got["url"], got["page_state_sha"], got["token_id"],
                    got["transport_nonce"])):
            raise ValueError("approval fields must be non-empty strings")
        if not all(isinstance(got[k], str) for k in ("target_identity", "form_action", "form_method")):
            raise ValueError("approval identity fields must be strings")
        ApprovalToken(got["action_kind"], got["target_label"], got["url"], got["page_state_sha"],
                      got["target_identity"], got["form_action"], got["form_method"])
        return got
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"APPROVAL_INVALID: malformed approval transport ({e})") from e


def _decode_approval_transport(data) -> dict:
    """Validate the one-time private transport generated by _approval_transport (stdin or worker memory)."""
    if not isinstance(data, dict) or data.get("transport") != "atlas-approval-v1":
        raise RuntimeError("APPROVAL_INVALID: missing or unknown private approval transport")
    got = _validate_approval_payload(data)
    got["transport"] = data["transport"]
    return got


def _approval_from_stdin() -> dict | None:
    """Read the cold subprocess's one-line private transport. Never treat ambient environment JSON as approval."""
    env = __import__("os").environ
    if env.pop("ATLAS_APPROVAL_STDIN", None) != "1":
        return None
    line = sys.stdin.readline()
    if not line:
        raise RuntimeError("APPROVAL_INVALID: missing private approval transport on stdin")
    try:
        return _decode_approval_transport(json.loads(line))
    except json.JSONDecodeError as e:
        raise RuntimeError(f"APPROVAL_INVALID: malformed private approval transport ({e})") from e


def _activate_runtime_approval(payload: dict) -> dict:
    """Activate exactly one runtime for an issued transport; replaying the same transport fails closed."""
    if not _approval_ledger_activate(payload["token_id"], payload["transport_nonce"]):
        raise RuntimeError("APPROVAL_TOKEN_USED: this approval token_id has already activated a runtime")
    return payload


def _runtime_approval(approval, private_payload=None) -> dict | None:
    """Approval visible inside one script run: an explicit object, or validated one-time process-private transport."""
    if approval is not None:
        return _activate_runtime_approval(_validate_approval_payload(json.loads(_approval_transport(approval))))
    if private_payload is not None:
        return _activate_runtime_approval(_decode_approval_transport(private_payload))
    return None


def _commit_guard_js(approval: dict | None = None) -> tuple[str, str, str]:
    data = dict(approval) if approval else None
    if data is not None:
        data["run_id"] = secrets.token_hex(16)
    release_key = secrets.token_hex(32)
    approval_endpoint = "/__atlas_commit_approval_" + secrets.token_hex(24)
    script = (COMMIT_GUARD_JS.replace("__ATLAS_APPROVAL__", json.dumps(data, ensure_ascii=False))
              .replace("__ATLAS_RELEASE_KEY__", json.dumps(release_key))
              .replace("__ATLAS_APPROVAL_ENDPOINT__", json.dumps(approval_endpoint)))
    return script, release_key, approval_endpoint


def _commit_state_channel():
    local = threading.local()

    def state_for(page):
        state = getattr(local, "state", None)
        return state if state is not None and state.get("page") is page else None

    def set_state(state):
        old = getattr(local, "state", None)
        local.state = state
        return old

    def reset_state(old):
        if old is None:
            try:
                del local.state
            except AttributeError:
                pass
        else:
            local.state = old

    return state_for, set_state, reset_state


_commit_state_for, _commit_state_set, _commit_state_reset = _commit_state_channel()


def _commit_error_text(reason: str, label: str) -> str:
    if reason == "invalid_commit_target":
        return ("COMMIT_BLOCKED: commit_with_approval accepts only a CSS/text selector or a real Playwright locator "
                "belonging to the trusted page; the commit was cancelled before any key or click was exposed.")
    if reason == "state_mismatch":
        return ("APPROVAL_STATE_MISMATCH: the live URL, target identity, form action/method, target label or "
                "page state no longer matches the approval; the commit was cancelled before any request was sent.")
    if reason == "unsupported_frame_state":
        return ("APPROVAL_UNSUPPORTED_FRAME_STATE: this page contains a frame whose state cannot be hashed, so "
                "Atlas cannot bind an approval to the complete page state; the commit was cancelled.")
    if reason == "approval_consumed":
        return (f"COMMIT_BLOCKED: the approval token was already used; the commit click/submit on "
                f"{label!r} was cancelled.")
    if reason == "approval_unavailable":
        return (f"COMMIT_BLOCKED: the authoritative approval check was unavailable; the commit click/submit on "
                f"{label!r} was cancelled.")
    return (f"COMMIT_BLOCKED: Atlas never confirms, books, pays, orders, deletes, sends, transfers or checks out "
            f"without explicit approval; the click/submit on {label!r} was cancelled. Stop on the availability / "
            f"cart / review page.")


class CommitBlockedError(RuntimeError):
    """A commit helper refused to act before any click/submit; carries the state the user could inspect."""

    def __init__(self, reason: str, payload: dict | None = None):
        self.reason = reason
        self.payload = payload or {}
        self.error = _commit_error_text(reason, str(self.payload.get("target_label") or "commit"))
        super().__init__(self.error)


def _commit_matches(approval: dict, payload: dict) -> bool:
    if any(approval.get(k) != payload.get(k) for k in ("action_kind", "target_label", "url", "page_state_sha")):
        return False
    # v2 tokens carry these fields explicitly as well as inside page_state_sha; older four-field tokens are still
    # bound by the v2 digest because the digest itself is part of the exact comparison.
    return all(not approval.get(k) or approval.get(k) == payload.get(k)
               for k in ("target_identity", "form_action", "form_method"))


def _commit_decision(state: dict, payload: dict, consume: bool = False) -> dict:
    """Python-authoritative approval decision. Only this function may spend the one commit in a browser run."""
    with state["lock"]:
        reason = ""
        if payload.get("unsupported_frame_state"):
            reason = "unsupported_frame_state"
        elif not state.get("payload"):
            reason = "no_approval"
        elif state.get("spent"):
            reason = "approval_consumed"
        elif not _commit_matches(state["payload"], payload):
            reason = "state_mismatch"
        allow = not reason
        if allow and consume:
            state["spent"] = True
        return {"allow": allow, "reason": reason}


def _commit_mark_used(state: dict, payload) -> None:
    # The authoritative consumption happened in _commit_decision before the commit was released; this callback is
    # deliberately redundant so a missed storage write or page reload can never resurrect the approval.
    with state["lock"]:
        state["spent"] = True


def _record_commit_blocked(state: dict | None, payload: dict, reason: str) -> None:
    if state is None:
        return
    p = dict(payload)
    p["guard_reason"] = reason
    if len(state["blocked"]) < 100:
        state["blocked"].append(p)


def _commit_url_parts(url: str):
    try:
        p = urllib.parse.urlsplit(url)
        return (p.scheme.lower(), p.netloc.lower(), p.path or "/",
                tuple(urllib.parse.parse_qsl(p.query, keep_blank_values=True)))
    except Exception:  # noqa: BLE001 - an unparsable URL can never match an approved expectation
        return ("", "", str(url), ())


def _form_body_pairs(body: str):
    try:
        return tuple(urllib.parse.parse_qsl(body or "", keep_blank_values=True))
    except Exception:  # noqa: BLE001
        return (("__unparseable__", str(body)),)


def _commit_submission_matches(spec: dict, method: str, url: str, body: str) -> bool:
    if str(spec.get("method") or "").upper() != method.upper():
        return False
    if _commit_url_parts(str(spec.get("url") or "")) != _commit_url_parts(url):
        return False
    if method.upper() in ("GET", "HEAD", "OPTIONS"):
        return True
    return _form_body_pairs(str(spec.get("body") or "")) == _form_body_pairs(body or "")


def _prune_commit_submissions(state: dict) -> None:
    now = time.monotonic()
    state["submissions"] = [s for s in state.get("submissions", []) if s.get("expires", 0) > now]


def _register_commit_submission(state: dict, data: dict) -> dict:
    """Remember one exact form/anchor request the browser guard has just re-checked, for one network write only."""
    try:
        method = str(data.get("method") or "").upper()
        url = str(data.get("url") or "")
        body = data.get("body")
        payload = data.get("payload") if isinstance(data.get("payload"), dict) else {}
        approved = bool(data.get("approved"))
        if method not in ("GET", "POST", "PUT", "PATCH", "DELETE") or not url.startswith(("http://", "https://")):
            raise ValueError("bad outgoing request expectation")
        if not isinstance(body, str) or len(body) > 200000 or len(url) > 8000:
            raise ValueError("oversized outgoing request expectation")
        if approved and (not state.get("spent") or not state.get("payload")
                         or not _commit_matches(state["payload"], payload)):
            raise ValueError("outgoing request expectation does not match the consumed approval")
        spec = {"method": method, "url": url, "body": body, "approved": approved, "payload": dict(payload),
                "expires": time.monotonic() + 10}
        with state["lock"]:
            _prune_commit_submissions(state)
            if len(state["submissions"]) >= 100:
                raise ValueError("too many outgoing request expectations")
            state["submissions"].append(spec)
        return {"allow": True}
    except Exception:  # noqa: BLE001 - any expectation transport failure must fail closed
        return {"allow": False, "reason": "approval_unavailable"}


def _take_commit_submission(state: dict, method: str, url: str, body: str) -> dict | None:
    with state["lock"]:
        _prune_commit_submissions(state)
        for i, spec in enumerate(state.get("submissions", [])):
            if _commit_submission_matches(spec, method, url, body):
                return state["submissions"].pop(i)
    return None


def _pending_commit_submission(state: dict, approved_get: bool = False) -> dict | None:
    with state["lock"]:
        _prune_commit_submissions(state)
        for spec in state.get("submissions", []):
            if not approved_get or (spec.get("approved") and spec.get("method") == "GET"):
                return dict(spec)
    return None


def _abort_commit_request(state: dict, route, reason: str, spec: dict | None = None) -> None:
    req = route.request
    payload = dict((spec or {}).get("payload") or {})
    if not payload.get("page_state_sha"):
        payload = {"action_kind": "commit", "target_label": "unapproved network write", "target_identity": "",
                   "form_action": req.url, "form_method": req.method.lower(), "url": req.url,
                   "page_state_sha": "0" * 64,
                   "summary": f"commit: unapproved network write {req.method} {req.url}"}
    payload["network_method"] = req.method
    payload["network_url"] = req.url
    _record_commit_blocked(state, payload, reason)
    route.abort()


COMMIT_GUARD_JS = r"""((approval, releaseKey, approvalEndpoint) => {
  const RX = /(^|[^a-z])(confirm[\s_-]*(and|&)[\s_-]*pay|confirm[\s_-]+(my[\s_-]+)?(booking|reservation|order|purchase|payment)|complete[\s_-]+(my[\s_-]+)?(booking|reservation|order|purchase|payment)|place[\s_-]+(my[\s_-]+)?(order|booking)|pay[\s_-]+now|pay[\s_-]+[£$€]\s?\d|buy[\s_-]+now|(proceed|continue|go)[\s_-]+to[\s_-]+(checkout|check out|payment)|check[\s-]?out(?![\s-]*(date|day|time|from|on|in)\b)|submit[\s_-]+(order|booking|reservation|payment|purchase)|purchase|pay|delete|send|book|transfer|order[\s_-]+(now|flight|flights|ticket|tickets|item|items|food|purchase))([^a-z]|$)/i;
  const EXACT = /^\W*(confirm|pay|order)\W*$/i;
  const IN_CHILD_FRAME = window !== window.top;
  const normFull = (x) => (typeof x === 'string' ? x : '').replace(/\s+/g, ' ').trim();
  const labelOf = (c) => {
    if (!c) return '';
    const root = c.getRootNode();
    const labelled = normFull(c.getAttribute('aria-labelledby')).split(/\s+/)
      .map((id) => root.getElementById(id)?.textContent || '').join(' ');
    let first = '';
    for (const x of [labelled, c.getAttribute('aria-label'), c.innerText, c.value, c.getAttribute('title'), c.getAttribute('alt')]) {
      const t = normFull(x);
      if (!t) continue;
      if (!first) first = t;
      if (RX.test(t) || EXACT.test(t)) return t;  // the binding label is the commit label, not a harmless fallback
    }
    return first;
  };
  const hit = (c) => {
    const t = labelOf(c);
    return t && (RX.test(t) || EXACT.test(t)) ? t : null;
  };
  const actionKind = (t) => {
    if (/(^|[^a-z])purchase([^a-z]|$)/i.test(t)) return 'purchase';
    if (/(^|[^a-z])(pay|payment)([^a-z]|$)/i.test(t)) return 'payment';
    if (/(^|[^a-z])order([^a-z]|$)/i.test(t)) return 'order';
    if (/(^|[^a-z])delete([^a-z]|$)/i.test(t)) return 'delete';
    if (/(^|[^a-z])send([^a-z]|$)/i.test(t)) return 'send';
    if (/(^|[^a-z])(book|booking|reservation)([^a-z]|$)/i.test(t)) return 'booking';
    if (/(^|[^a-z])transfer([^a-z]|$)/i.test(t)) return 'transfer';
    if (/(^|[^a-z])check[\s-]?out([^a-z]|$)/i.test(t)) return 'checkout';
    return 'commit';
  };
  const sha256 = (text) => {
    const K = [0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2];
    const rr = (v, n) => (v >>> n) | (v << (32 - n));
    const data = Array.from(new TextEncoder().encode(text));
    const bitLen = data.length * 8;
    const bitHi = Math.floor(bitLen / 0x100000000), bitLo = bitLen >>> 0;
    data.push(0x80);
    while (data.length % 64 !== 56) data.push(0);
    for (const x of [bitHi, bitLo]) data.push((x >>> 24) & 255, (x >>> 16) & 255, (x >>> 8) & 255, x & 255);
    const H = [0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19];
    const w = new Array(64);
    for (let j = 0; j < data.length; j += 64) {
      for (let i = 0; i < 16; i++) {
        const k = j + i * 4;
        w[i] = ((data[k] << 24) | (data[k + 1] << 16) | (data[k + 2] << 8) | data[k + 3]) >>> 0;
      }
      for (let i = 16; i < 64; i++) {
        const s0 = (rr(w[i - 15], 7) ^ rr(w[i - 15], 18) ^ (w[i - 15] >>> 3)) >>> 0;
        const s1 = (rr(w[i - 2], 17) ^ rr(w[i - 2], 19) ^ (w[i - 2] >>> 10)) >>> 0;
        w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
      }
      let a = H[0], b = H[1], c = H[2], d = H[3], e = H[4], f = H[5], g = H[6], h = H[7];
      for (let i = 0; i < 64; i++) {
        const S1 = (rr(e, 6) ^ rr(e, 11) ^ rr(e, 25)) >>> 0;
        const ch = ((e & f) ^ ((~e) & g)) >>> 0;
        const t1 = (h + S1 + ch + K[i] + w[i]) >>> 0;
        const S0 = (rr(a, 2) ^ rr(a, 13) ^ rr(a, 22)) >>> 0;
        const maj = ((a & b) ^ (a & c) ^ (b & c)) >>> 0;
        const t2 = (S0 + maj) >>> 0;
        h = g; g = f; f = e; e = (d + t1) >>> 0; d = c; c = b; b = a; a = (t1 + t2) >>> 0;
      }
      H[0] = (H[0] + a) >>> 0; H[1] = (H[1] + b) >>> 0; H[2] = (H[2] + c) >>> 0; H[3] = (H[3] + d) >>> 0;
      H[4] = (H[4] + e) >>> 0; H[5] = (H[5] + f) >>> 0; H[6] = (H[6] + g) >>> 0; H[7] = (H[7] + h) >>> 0;
    }
    return H.map((x) => ('00000000' + x.toString(16)).slice(-8)).join('');
  };
  const domPath = (el) => {
    const parts = [];
    let n = el;
    while (n && n.nodeType === 1) {
      const tag = n.tagName.toLowerCase();
      let i = 1;
      for (let sib = n.previousElementSibling; sib; sib = sib.previousElementSibling) {
        if (sib.tagName === n.tagName) i++;
      }
      parts.unshift(tag + ':nth-of-type(' + i + ')');
      if (n.parentElement) {
        n = n.parentElement;
      } else {
        const root = n.getRootNode && n.getRootNode();
        if (root && root.host) {
          parts.unshift('#shadow-root');
          n = root.host;
        } else {
          n = null;
        }
      }
    }
    return parts.join('>');
  };
  const formOf = (c) => !c ? null : (c.tagName === 'FORM' ? c : (c.form || null));
  const formBits = (c) => {
    const f = formOf(c);
    if (!f) return ['', ''];
    let action = '', method = '';
    try {
      const actionOverride = c && typeof c.formAction === 'string' && c.hasAttribute && c.hasAttribute('formaction');
      action = actionOverride ? c.formAction : f.action;
      if (!action) action = f.getAttribute('action') || String(location.href);
      action = new URL(action, document.baseURI).href;
    } catch (e) {
      action = String((f.getAttribute && f.getAttribute('action')) || '');
    }
    try {
      const methodOverride = c && typeof c.formMethod === 'string' && c.hasAttribute && c.hasAttribute('formmethod');
      method = String((methodOverride ? c.formMethod : f.method) || 'get').toLowerCase();
    } catch (e) {
      method = String((f.getAttribute && f.getAttribute('method')) || 'get').toLowerCase();
    }
    return [action, method];
  };
  const visibleText = (root) => {
    if (root.nodeType === 9) {
      const b = root.body;
      return normFull(b ? b.innerText || b.textContent || '' : '');
    }
    const doc = root.ownerDocument;
    if (!doc || !doc.createTreeWalker || !doc.defaultView) return '';
    const out = [];
    const walker = doc.createTreeWalker(root, 4, {
      acceptNode(node) {
        let a = node.parentElement;
        if (!a) return 2;
        while (a) {
          if (/^(SCRIPT|STYLE|NOSCRIPT|TEMPLATE)$/.test(a.tagName)) return 2;
          const cs = doc.defaultView.getComputedStyle(a);
          if (cs.display === 'none' || cs.visibility === 'hidden' || cs.visibility === 'collapse') return 2;
          if (a.parentElement) {
            a = a.parentElement;
          } else {
            const r = a.getRootNode && a.getRootNode();
            a = r && r.host ? r.host : null;
          }
        }
        return 1;
      }
    });
    for (let n = walker.nextNode(); n; n = walker.nextNode()) out.push(n.nodeValue || '');
    return normFull(out.join(' '));
  };
  const NAV_STEP = /^\W*(next|continue|next\s+step|continue\s+next|back|previous)\W*$/i;
  const MUTATING_METHOD = /^(post|put|patch|delete)$/i;
  const FINAL_FORM_RX = /(confirm|payment|purchase|order|booking|reservation|checkout|check\s*out|finish|complete|transfer|delete)/i;
  const mutatingMethod = (m) => MUTATING_METHOD.test(String(m || 'get'));
  const navigationStep = (c) => !!(c && NAV_STEP.test(labelOf(c)));
  const formCommitContext = (f) => {
    if (!f) return false;
    const bits = [f.id || '', f.getAttribute('name') || '', f.className || '', f.getAttribute('action') || '',
      visibleText(f).slice(0, 500)].join(' ');
    return FINAL_FORM_RX.test(bits) || /account[^a-z0-9]{0,30}delete|delete[^a-z0-9]{0,30}account/i.test(bits);
  };
  const commitCause = (c, f) => {
    const labelHit = hit(c);
    if (labelHit) return labelHit;
    const form = f || formOf(c) || (c && c.tagName === 'FORM' ? c : null);
    if (!form) return null;
    const isForm = c && c.tagName === 'FORM';
    if (!isForm && c && !submitter(c)) return null;
    const method = formBits(isForm ? form : (c || form))[1];
    if (formCommitContext(form)) return labelOf(c) || labelOf(form) || 'commit form';
    if (mutatingMethod(method) && !navigationStep(c)) return labelOf(c) || 'mutating form submission';
    return null;
  };
  const collectState = () => {
    const fields = [], buttons = [], texts = [], badFrames = [], forms = [], links = [];
    const formKeys = new Map();
    const resolveUrl = (value, doc) => {
      try {
        return new URL(value || '', (doc && doc.baseURI) || document.baseURI).href;
      } catch (e) {
        return String(value || '');
      }
    };
    const ownerBits = (e) => {
      const explicit = e.getAttribute('form') || '';
      let owner = '';
      try {
        if (e.form) owner = formKeys.get(e.form) || 'external:' + domPath(e.form) + ':' + (e.form.id || '');
      } catch (err) {}
      return [owner, explicit];
    };
    const visit = (root, prefix) => {
      let text = '';
      try { text = visibleText(root); } catch (e) {}
      if (text) texts.push(text);
      for (const f of root.querySelectorAll('form')) {
        const path = prefix + domPath(f);
        let action = '', method = 'get';
        try {
          action = resolveUrl(f.action || f.getAttribute('action') || f.ownerDocument.location.href, f.ownerDocument);
        } catch (e) {
          action = String((f.getAttribute && f.getAttribute('action')) || '');
        }
        try { method = String(f.method || 'get').toLowerCase(); } catch (e) {}
        const key = forms.length + '|' + path + '|' + (f.id || '');
        formKeys.set(f, key);
        forms.push([forms.length, path, f.id || '', f.getAttribute('name') || '', action, method]);
      }
      for (const e of root.querySelectorAll('input, select, textarea')) {
        const [owner, explicit] = ownerBits(e);
        fields.push([
          fields.length, prefix + domPath(e), e.tagName.toLowerCase(), e.getAttribute('type') || '',
          e.getAttribute('name') || '', e.id || '', e.getAttribute('aria-label') || '',
          e.tagName === 'SELECT' ? [...e.selectedOptions].map((o) => o.value) : String(e.value ?? ''),
          !!e.checked, !!e.disabled, !!e.readOnly, owner, explicit]);
      }
      for (const e of root.querySelectorAll('button, input[type=submit], input[type=button], input[type=image]')) {
        const [owner, explicit] = ownerBits(e);
        let actionOverride = '', methodOverride = '', effectiveAction = '', effectiveMethod = '';
        try {
          if (e.hasAttribute('formaction')) actionOverride = e.formAction || e.getAttribute('formaction') || '';
          if (e.hasAttribute('formmethod')) methodOverride = e.formMethod || e.getAttribute('formmethod') || '';
          effectiveAction = actionOverride || (e.form ? (e.form.action || e.form.getAttribute('action') || '') : '');
          effectiveAction = effectiveAction ? resolveUrl(effectiveAction, e.ownerDocument) : '';
          effectiveMethod = String(methodOverride || (e.form ? e.form.method : '') || '').toLowerCase();
        } catch (err) {}
        buttons.push([buttons.length, prefix + domPath(e), e.tagName.toLowerCase(),
          String(e.getAttribute('type') || '').toLowerCase(), e.getAttribute('name') || '', String(e.value ?? ''),
          e.id || '', !!e.disabled, owner, explicit, actionOverride, effectiveAction,
          methodOverride.toLowerCase(), effectiveMethod]);
      }
      for (const e of root.querySelectorAll('a[href], area[href]')) {
        let href = '';
        try { href = e.href || resolveUrl(e.getAttribute('href'), e.ownerDocument); } catch (err) {
          href = String(e.getAttribute('href') || '');
        }
        links.push([links.length, prefix + domPath(e), e.tagName.toLowerCase(), href,
          e.getAttribute('href') || '', e.getAttribute('target') || '']);
      }
      for (const e of root.querySelectorAll('*')) {
        if (e.shadowRoot) visit(e.shadowRoot, prefix + domPath(e) + '#shadow/');
        if (e.tagName !== 'IFRAME') continue;
        let doc = null, bad = false;
        try {
          const rawSrc = e.getAttribute('src');
          if (rawSrc) {
            const frameOrigin = new URL(e.src || rawSrc, e.ownerDocument.baseURI).origin;
            if (frameOrigin !== 'null' && frameOrigin !== e.ownerDocument.location.origin) bad = true;
          }
          doc = e.contentDocument;
          if (!doc || !doc.documentElement) bad = true;
          else void doc.nodeType;
        } catch (err) {
          bad = true;
        }
        if (bad) badFrames.push(prefix + domPath(e));
        else visit(doc, prefix + domPath(e) + '#frame/');
      }
    };
    visit(document, '');
    return {fields, buttons, forms, links, text: normFull(texts.join(' ')), badFrames};
  };
  const stateFor = (c) => {
    const targetLabel = labelOf(c);
    const targetIdentity = domPath(c);
    const [formAction, formMethod] = formBits(c);
    const url = String(location.href);
    const collected = collectState();
    const text = collected.text;
    const submitterBits = !c ? [] : [c.tagName.toLowerCase(), String(c.getAttribute('type') || '').toLowerCase(),
      c.getAttribute('name') || '', String(c.value ?? ''), targetIdentity];
    const material = JSON.stringify(['atlas-commit-state-v4', url, targetLabel, targetIdentity,
      formAction, formMethod, text, collected.forms, collected.fields, collected.buttons, collected.links,
      submitterBits]);
    return {target_label: targetLabel, target_identity: targetIdentity, form_action: formAction,
      form_method: formMethod, url, page_state_sha: sha256(material), text,
      unsupported_frame_state: IN_CHILD_FRAME || collected.badFrames.length > 0, bad_frames: collected.badFrames};
  };
  const payloadFor = (c, eventKind) => {
    const s = stateFor(c), kind = actionKind(s.target_label);
    return {action_kind: kind, target_label: s.target_label, target_identity: s.target_identity,
      form_action: s.form_action, form_method: s.form_method, url: s.url, page_state_sha: s.page_state_sha,
      summary: kind + ': ' + s.target_label + ' at ' + s.url + ' — ' + s.text.slice(0, 240),
      event_kind: eventKind, unsupported_frame_state: s.unsupported_frame_state, bad_frames: s.bad_frames};
  };
  let consumed = false;
  let activation = null;
  let release = null;
  let submitBypass = null;
  const storeKey = '__atlas_commit_used_' + ((approval && (approval.run_id || approval.token_id)) || 'none');
  const storedUsed = () => {
    if (!approval) return false;
    try { if (sessionStorage.getItem(storeKey)) return true; } catch (e) {}
    try { if (localStorage.getItem(storeKey)) return true; } catch (e) {}
    return false;
  };
  const markUsed = () => {
    consumed = true;
    try { sessionStorage.setItem(storeKey, '1'); } catch (e) {}
    try { localStorage.setItem(storeKey, '1'); } catch (e) {}
  };
  const samePayload = (a, b) => a && b && ['action_kind', 'target_label', 'target_identity', 'form_action',
    'form_method', 'url', 'page_state_sha'].every((k) => a[k] === b[k]);
  const releaseProblem = (expected, live) => {
    if (!expected || !live) return 'state_mismatch';
    if (expected.unsupported_frame_state || live.unsupported_frame_state) return 'unsupported_frame_state';
    return samePayload(expected, live) ? '' : 'state_mismatch';
  };
  const approvalMatches = (p) => approval && !p.unsupported_frame_state && approval.action_kind === p.action_kind &&
    approval.target_label === p.target_label && approval.url === p.url && approval.page_state_sha === p.page_state_sha &&
    ['target_identity', 'form_action', 'form_method'].every((k) => !approval[k] || approval[k] === p[k]);
  const localReason = (p) => {
    if (p.unsupported_frame_state) return 'unsupported_frame_state';
    if (!approval) return 'no_approval';
    if (consumed || storedUsed()) return 'approval_consumed';
    return approvalMatches(p) ? '' : 'state_mismatch';
  };
  const report = (p, reason) => {
    p.guard_reason = reason;
    try { window.__atlasCommitBlocked(p); } catch (e) {}
    return false;
  };
  const control = (e) => e && e.closest && e.closest('button, a, [role=button], input[type=submit], input[type=button], input[type=image]');
  const eventControl = (ev) => {
    if (ev && typeof ev.composedPath === 'function') {
      for (const n of ev.composedPath()) {
        const c = control(n);
        if (c) return c;
      }
    }
    return control(ev && ev.target);
  };
  const stop = (ev) => { ev.preventDefault(); ev.stopImmediatePropagation(); };
  const submitter = (c) => {
    if (!c || !c.form) return false;
    const type = String(c.getAttribute('type') || '').toLowerCase();
    return (c.tagName === 'BUTTON' && type !== 'button' && type !== 'reset') ||
      (c.tagName === 'INPUT' && (type === 'submit' || type === 'image'));
  };
  const armRelease = (c, p, kind) => {
    release = {control: c, payload: p, kind};
    return release;
  };
  const activate = (c, p, source) => {
    if (!submitter(c)) return;
    const a = {form: c.form, submitter: c, payload: p, source};
    activation = a;
    const cleanup = (ev) => {
      if (ev.defaultPrevented && activation === a) activation = null;
      window.removeEventListener('click', cleanup, false);
    };
    window.addEventListener('click', cleanup, false);
    setTimeout(() => {
      if (activation === a) activation = null;
      window.removeEventListener('click', cleanup, false);
    }, 0);
  };
  const performClick = (c, p) => {
    const r = armRelease(c, p, 'click');
    try {
      c.click();
    } finally {
      if (release === r) release = null;
      if (activation && activation.source === r) activation = null;
    }
  };
  const performSubmit = (c, p) => {
    const f = formOf(c);
    if (!f) return report(p, 'state_mismatch');
    const sub = submitter(c) && c.form === f ? c : null;
    const bypass = {form: f, submitter: sub, control: c, payload: p};
    submitBypass = bypass;
    try {
      if (sub) f.requestSubmit(sub);
      else f.requestSubmit();
    } finally {
      if (submitBypass === bypass) submitBypass = null;
    }
  };
  const compactPayload = (p) => ({
    action_kind: p.action_kind || 'commit', target_label: p.target_label || 'commit',
    target_identity: p.target_identity || '', form_action: p.form_action || '', form_method: p.form_method || '',
    url: p.url || '', page_state_sha: p.page_state_sha || '', summary: p.summary || '',
    unsupported_frame_state: !!p.unsupported_frame_state});
  const formPayload = (f, sub) => {
    try {
      const fd = sub ? new FormData(f, sub) : new FormData(f);
      return new URLSearchParams(fd).toString();
    } catch (e) {
      try { return new URLSearchParams(new FormData(f)).toString(); } catch (err) { return null; }
    }
  };
  const outgoingFor = (c, f, sub) => {
    if (f) {
      const control = sub || (submitter(c) && c.form === f ? c : null);
      const bits = formBits(control || c || f);
      const method = String(bits[1] || 'get').toLowerCase();
      let url = bits[0] || String(location.href);
      const data = formPayload(f, control);
      if (data === null) return {method, url, body: null, kind: 'form'};
      let body = '';
      if (method === 'get') {
        try {
          const u = new URL(url, document.baseURI);
          u.search = data;
          url = u.href;
        } catch (e) {}
      } else {
        body = data;
      }
      return {method, url, body, kind: 'form'};
    }
    if (c && c.tagName === 'A') {
      let url = '';
      try { url = c.href || new URL(c.getAttribute('href') || '', document.baseURI).href; } catch (e) {
        url = String(c.getAttribute('href') || '');
      }
      return {method: 'GET', url, body: '', kind: 'anchor'};
    }
    return {method: '', url: '', body: '', kind: 'script'};
  };
  const pythonPost = (obj) => {
    // A synchronous XHR is intentional: Python must atomically consume the one approval or register the exact
    // outgoing request BEFORE the click/submit is released. The random endpoint never reaches the site.
    try {
      const x = new XMLHttpRequest();
      x.open('POST', approvalEndpoint, false);
      x.setRequestHeader('content-type', 'application/json');
      x.send(JSON.stringify(obj));
      if (x.status !== 200) return {allow: false, reason: 'approval_unavailable'};
      return JSON.parse(x.responseText || '{}');
    } catch (e) {
      return {allow: false, reason: 'approval_unavailable'};
    }
  };
  const pythonDecision = (p) => pythonPost(p);
  const registerOutgoing = (c, f, sub, approved, p) => {
    const req = outgoingFor(c, f, sub);
    if (req.kind === 'anchor' && !/^https?:\/\//i.test(req.url || '')) return true;  // hash/javascript anchors send no HTTP write
    if (!req.method || !req.url || req.body === null || !/^https?:\/\//i.test(req.url)) return false;
    req.atlas_submission = 'expect';
    req.approved = !!approved;
    req.page_state_sha = (p && p.page_state_sha) || '';
    req.payload = compactPayload(p || {});
    const d = pythonPost(req);
    return !!(d && d.allow);
  };
  const askPython = (c, p, kind) => {
    const d = pythonDecision(p);
    if (!d || !d.allow) return report(p, (d && d.reason) || 'approval_consumed');
    markUsed();
    try { window.__atlasCommitUsed(p); } catch (e) {}
    if (kind === 'click') performClick(c, p);
    else setTimeout(() => performSubmit(c, p), 0);  // a submit cannot be re-entered inside its own dispatch
  };
  try {
    Object.defineProperty(window, '__atlasCommitState', {
      value: (c) => payloadFor(c, 'api'), configurable: false, writable: false});
    Object.defineProperty(window, '__atlasCommitRelease', {
      value: (c, key, approvedPayload) => {
        if (key !== releaseKey || !c || !approvedPayload || approvedPayload.unsupported_frame_state ||
            !approvalMatches(approvedPayload)) return false;
        armRelease(c, Object.assign({}, approvedPayload), c.tagName === 'FORM' ? 'form' : 'click');
        return true;
      }, configurable: false, writable: false});
  } catch (e) {}
  window.addEventListener('click', (ev) => {
    const c = eventControl(ev);
    if (!c) return;
    if (release && release.kind === 'click' && c === release.control) {
      const r = release;
      release = null;
      const p = payloadFor(c, 'click');
      const problem = releaseProblem(r.payload, p);
      if (problem) {
        report(p, problem);
        return stop(ev);
      }
      if (submitter(c)) {
        activate(c, p, r);
        return;
      }
      if (!registerOutgoing(c, null, null, true, p)) {
        report(p, 'approval_unavailable');
        return stop(ev);
      }
      return;
    }
    const cause = commitCause(c);
    if (!cause) return;
    const p = payloadFor(c, 'click');
    stop(ev);  // even a matching approval is released by Python asynchronously, never by ambient JS state
    const reason = localReason(p);
    if (reason) return report(p, reason);
    askPython(c, p, 'click');
  }, true);
  window.addEventListener('submit', (ev) => {
    const f = ev.target;
    if (release && release.kind === 'form' && f === release.control) {
      const r = release;
      release = null;
      const p = payloadFor(r.control, 'submit');
      const problem = releaseProblem(r.payload, p);
      if (problem) {
        report(p, problem);
        return stop(ev);
      }
      if (!registerOutgoing(r.control, f, ev.submitter, true, p)) {
        report(p, 'approval_unavailable');
        return stop(ev);
      }
      return;
    }
    if (submitBypass && f === submitBypass.form && ev.submitter === submitBypass.submitter) {
      const b = submitBypass;
      submitBypass = null;
      const p = payloadFor(b.control || b.submitter || f, 'submit');
      const problem = releaseProblem(b.payload, p);
      if (problem) {
        report(p, problem);
        return stop(ev);
      }
      if (!registerOutgoing(b.control || b.submitter || f, f, ev.submitter, true, p)) {
        report(p, 'approval_unavailable');
        return stop(ev);
      }
      return;
    }
    if (activation && f === activation.form && ev.submitter === activation.submitter) {
      const a = activation;
      activation = null;
      const p = payloadFor(a.submitter, 'submit');
      const problem = releaseProblem(a.payload, p);
      if (problem) {
        report(p, problem);
        return stop(ev);
      }
      if (!registerOutgoing(a.submitter, f, ev.submitter, true, p)) {
        report(p, 'approval_unavailable');
        return stop(ev);
      }
      return;
    }
    activation = null;
    const s = ev.submitter || (f && f.querySelector && f.querySelector('button:not([type=button]):not([type=reset]), input[type=submit], input[type=image]'));
    const c = control(s);
    const cause = commitCause(c, f);
    if (!cause) {
      if (f && mutatingMethod(formBits(c || f)[1])) {
        const target = c || f;
        const p = payloadFor(target, 'submit');
        if (!registerOutgoing(c, f, ev.submitter, false, p)) {
          report(p, 'approval_unavailable');
          return stop(ev);
        }
      }
      return;
    }
    const target = c || f;
    const p = payloadFor(target, 'submit');
    stop(ev);
    const reason = localReason(p);
    if (reason) return report(p, reason);
    askPython(c, p, 'submit');
  }, true);
})(__ATLAS_APPROVAL__, __ATLAS_RELEASE_KEY__, __ATLAS_APPROVAL_ENDPOINT__);"""


def run_in_browser(browser, run, approval=None, _approval_payload=None):
    """One task in a fresh context of an open browser (used by main() and by the warm worker, atlas/worker.py).
    `approval` is an explicit ApprovalToken for one already-inspected pending commit; never a blanket allow flag."""
    env = __import__("os").environ
    ambient_approval = env.pop("ATLAS_APPROVAL_JSON", None)  # strip immediately: it can never be reused later
    out = {"answer": None, "error": None, "final_url": None}
    try:
        if ambient_approval and approval is None and _approval_payload is None:
            raise RuntimeError("APPROVAL_INVALID: ambient ATLAS_APPROVAL_JSON is not an approval transport; "
                               "pass approve_commit(pending_approval) explicitly")
        approval_payload = _runtime_approval(approval, _approval_payload)
    except RuntimeError as e:
        out["error"] = str(e)
        out["final_url"] = "about:blank"
        out["final_text"] = ""
        return out
    ss = env.get("ATLAS_STORAGE_STATE")  # signed-in runs: cookies from a temp file
    ctx = browser.new_context(user_agent=UA, **({"storage_state": ss} if ss else {}))
    try:
        if env.get("ATLAS_BLOCK_MEDIA", "1") == "1":  # on: replay_bench 20 Nov, 74/74 same answers
            ctx.route("**/*", lambda route: route.abort() if route.request.resource_type in BLOCK_TYPES
                      else route.fallback())
        sim = [tuple(x.split("=", 1)) for x in env.get("ATLAS_SIMULATE", "").split(";") if "=" in x]
        if sim:  # simulated redesign (demo only): rename class/id tokens in HTML documents
            def _h(route):
                if route.request.resource_type != "document":
                    return route.fallback()
                resp = route.fetch()
                body = resp.text()
                for a, b in sim:
                    body = re.sub(r"(?<=[\s\"'.#-])" + re.escape(a) + r"(?=[\s\"'])", b, body)
                route.fulfill(response=resp, body=body)
            ctx.route("**/*", _h)
        blocked = []
        approval_state = {"payload": approval_payload, "spent": False, "lock": threading.Lock(),
                          "blocked": blocked, "release_key": "", "submissions": []}
        guard_js, release_key, approval_endpoint = _commit_guard_js(approval_payload)
        approval_state["release_key"] = release_key
        ctx.expose_function("__atlasCommitBlocked", lambda t: blocked.append(t))
        ctx.expose_function("__atlasCommitUsed", lambda t: _commit_mark_used(approval_state, t))

        def _write_guard_route(route):
            """Default-deny browser writes; only the exact request the guard re-checked may go out."""
            req = route.request
            try:
                method = req.method.upper()
                if urllib.parse.urlsplit(req.url).path == approval_endpoint:
                    return route.fallback()
                try:
                    body = req.post_data or ""
                except Exception:  # noqa: BLE001 - an unreadable body can never match an approved write
                    body = "\0"
                spec = _take_commit_submission(approval_state, method, req.url, body)
                if spec is not None:
                    return route.fallback()
                if method in ("GET", "HEAD", "OPTIONS"):
                    nav = False
                    try:
                        nav = req.is_navigation_request() and req.frame.parent_frame is None
                    except Exception:  # noqa: BLE001
                        nav = False
                    pending_get = _pending_commit_submission(approval_state, approved_get=True)
                    if method == "GET" and nav and pending_get is not None:
                        return _abort_commit_request(approval_state, route, "state_mismatch", pending_get)
                    return route.fallback()
                pending = _pending_commit_submission(approval_state)
                return _abort_commit_request(approval_state, route,
                                             "state_mismatch" if pending is not None else "no_approval", pending)
            except Exception:  # noqa: BLE001 - the write guard itself must fail closed
                with __import__("contextlib").suppress(Exception):
                    _abort_commit_request(approval_state, route, "approval_unavailable")

        def _approval_route(route):
            try:
                payload = json.loads(route.request.post_data or "{}")
                if not isinstance(payload, dict):
                    raise ValueError("approval decision payload is not an object")
                if payload.get("atlas_submission") == "expect":
                    decision = _register_commit_submission(approval_state, payload)
                else:
                    decision = _commit_decision(approval_state, payload, consume=True)
            except Exception:  # noqa: BLE001 - any transport failure must fail closed
                decision = {"allow": False, "reason": "approval_unavailable"}
            route.fulfill(status=200, content_type="application/json", body=json.dumps(decision))

        ctx.route("**/*", _write_guard_route)
        ctx.route("**" + approval_endpoint, _approval_route)
        ctx.add_init_script(guard_js)
        page = ctx.new_page()
        approval_state["page"] = page
        approval_state["page_evaluate"] = page.evaluate
        approval_state["page_locator"] = page.locator
        try:
            from playwright.sync_api import ElementHandle, Locator
            approval_state["locator_first_property"] = Locator.first
            approval_state["locator_element_handle"] = Locator.element_handle
            approval_state["element_handle_click"] = ElementHandle.click
        except Exception:  # noqa: BLE001 - commit_with_approval fails closed when these trusted methods are absent
            pass
        # Model-written clicks/fills/waits default to Playwright's 30 s; a missing element then holds the whole
        # shot for 30 s before the repair can start. Navigation keeps 30 s (slow sites load, they don't vanish).
        act_ms = int(env.get("ATLAS_ACTION_TIMEOUT_MS", "10000") or 0)
        if act_ms > 0:
            page.set_default_timeout(act_ms)
            page.set_default_navigation_timeout(30000)
        # [method, url, main-frame navigation, sends a slot value]: read-only evidence for HTTP replay (compiled.py)
        reqs = out["requests"] = []
        vals = [str(v).casefold() for v in json.loads(env.get("ATLAS_PARAMS") or "{}").values() if str(v).strip()]

        def _req(r):
            try:
                nav = r.is_navigation_request() and r.frame.parent_frame is None
                write = r.method not in ("GET", "HEAD", "OPTIONS")
                if (nav or write) and len(reqs) < 300:
                    try:
                        body = (r.post_data or "") if write else ""
                    except Exception:  # noqa: BLE001 - binary body: count it as sending the value
                        body = "\0".join(vals)
                    sent = urllib.parse.unquote_plus(r.url + " " + body).casefold() if write else ""
                    reqs.append([r.method, r.url, nav, any(v in sent for v in vals)])
            except Exception:  # noqa: BLE001
                pass
        ctx.on("request", _req)
        _dl_finish()  # a fresh, empty download sandbox per run
        previous_commit_state = _commit_state_set(approval_state)
        try:
            out["answer"] = run(page)
        except CommitBlockedError as e:
            out["error"] = e.error
        except Exception as e:  # noqa: BLE001
            out["error"] = f"{type(e).__name__}: {str(e)[:400]}"
        finally:
            _commit_state_reset(previous_commit_state)
            dls = _dl_finish()
            if dls:
                out["downloads"] = dls
        out["final_url"] = page.url
        try:
            # Same page read as the CU harness (headings first, then main||body innerText, 200,000 chars =
            # PAGE_TEXT_GRADE_CAP) so both arms are graded on identical text. Prompts cap it themselves
            # (scriptgen.observe_text).
            d = page.evaluate(PAGE_TEXT_JS)
            NL = chr(10)
            heads = NL.join(" ".join(h.split()) for h in d.get("headings") or [] if h.strip())
            body = d.get("text", "")
            out["final_text"] = ((heads + NL + body) if heads and body.strip() else (heads or body))[:200000]
            # Long pages: the answer can sit past the 200,000-char read. Keep the body text around it for Atlas's own
            # grounding (full_text). Graders keep using final_text, so grading is unchanged.
            ans = out.get("answer")
            vals = [str(v).strip() for v in (ans.values() if isinstance(ans, dict) else [ans]) if v is not None]

            def fold(x):
                return " ".join(x.split()).casefold()
            arounds = []
            for v in vals[:12]:
                if v and len(body) >= 200000 and fold(v) not in fold(out["final_text"]):
                    around = page.evaluate(ANSWER_AROUND_JS, v)
                    if around:
                        arounds.append(around)
            if arounds:
                out["full_text"] = "\n...\n".join(arounds)
            out["final_title"] = page.title()
        except Exception:
            out["final_text"] = ""
        with __import__("contextlib").suppress(Exception):
            page.evaluate("() => 0")  # a round trip, so a pending __atlasCommitBlocked callback has been delivered
        if approval_state.get("spent"):
            out["used_approval"] = True
            out["commit_approved"] = True
        if blocked:
            raw = blocked[0] if isinstance(blocked[0], dict) else {}
            pending = {k: str(raw.get(k) or "") for k in
                       ("action_kind", "target_label", "target_identity", "form_action", "form_method",
                        "url", "page_state_sha", "summary")}
            if all(pending[k] for k in ("action_kind", "target_label", "url", "page_state_sha", "summary")):
                out["pending_approval"] = pending
            reason = str(raw.get("guard_reason") or "no_approval")
            label = pending.get("target_label") or str(raw)[:120]
            out["answer"] = None
            out["error"] = _commit_error_text(reason, label)
    finally:
        ctx.close()
    return out
# --- end helpers ---
