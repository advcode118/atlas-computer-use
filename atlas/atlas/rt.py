# --- Atlas runtime helpers (inlined verbatim into generated scripts; no Atlas import needed) ---
import json
import re
import sys  # noqa: F401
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


class _HttpJsonRedirect(urllib.request.HTTPRedirectHandler):
    """Validate every redirect hop before urllib is allowed to request it."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = urllib.parse.urlsplit(str(newurl or ""))
        endpoint = (parts.path or "/") + (("?" + parts.query) if parts.query else "")
        if HARD_WRITE_URL_RX.search(endpoint):
            raise RuntimeError("COMMIT_BLOCKED: checkout, payment, order, booking, deletion and funds-transfer "
                               "redirect destinations are never approvable")
        if MUTATING_GET_URL_RX.search(endpoint):
            raise RuntimeError("ACTION_APPROVAL_REQUIRED: mutating GET redirect destinations require browser human confirmation")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def http_json(url, items_path=None, fields=None):
    """No-browser tier: call the JSON endpoint the map found under the page."""
    # Non-browser requests identify themselves honestly (no browser UA); add contact info via ATLAS_CONTACT.
    parts = urllib.parse.urlsplit(str(url or ""))
    endpoint = (parts.path or "/") + (("?" + parts.query) if parts.query else "")
    if HARD_WRITE_URL_RX.search(endpoint):
        raise RuntimeError("COMMIT_BLOCKED: checkout, payment, order, booking, deletion and funds-transfer "
                           "endpoints are never approvable")
    if MUTATING_GET_URL_RX.search(endpoint):
        raise RuntimeError("ACTION_APPROVAL_REQUIRED: mutating GET endpoints require browser human confirmation")
    contact = __import__("os").environ.get("ATLAS_CONTACT", "")
    bot_ua = "atlas-prototype/0.1 (research" + (f"; contact: {contact}" if contact else "") + ")"
    req = urllib.request.Request(url, headers={"User-Agent": bot_ua, "Accept": "application/json"})
    opener = urllib.request.build_opener(_HttpJsonRedirect())
    with opener.open(req, timeout=20) as r:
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
  const all = document.body ? (document.body.innerText || document.body.textContent || "") : "";
  return {
    text: raw.slice(0, 200000),
    all_text: all.slice(0, 200000),
    headings: Array.from(document.querySelectorAll("h1, h2, h3, h4, h5, h6")).slice(0, 400).map((node) => {
      return (node.innerText || node.textContent || "").replace(/\s+/g, " ").trim().slice(0, 160);
    }).filter(Boolean)
  };
}"""


BLOCK_TYPES = {"image", "media", "font"}  # never needed to read a page; CSS stays (innerText depends on it)


# --- Runtime-verified evidence and deterministic computed answers -----------------------------------------
# Model arithmetic is not evidence. A script may only quote text that was live on an allowed page at capture
# time; Atlas code then re-does the count/sum/comparison itself and stores the audit trail in the result.
EVIDENCE_MAX_ITEMS = 200
EVIDENCE_MAX_LABEL_CHARS = 200
EVIDENCE_MAX_QUOTE_CHARS = 2000
UNIT_ALLOWLIST = frozenset({
    "", "$", "£", "€", "¥", "USD", "GBP", "EUR", "%", "kg", "g", "lb", "oz",
    "cm", "mm", "m", "km", "mi", "items",
})
LOGIN_PATH_RX = re.compile(r"(?i)(?:/(?:log-?in|sign[-_]?in|signin|login|auth|sso)(?:/|$|\?|\.)"
                           r"|/sessions?/new(?:/|$|\?|\.))")
PASSWORD_VISIBLE_JS = r"""() => [...document.querySelectorAll('input[type=password]')].some((e) => {
  const r = e.getBoundingClientRect();
  return r.width > 0 && r.height > 0;
})"""
NUMERIC_RX = re.compile(r"(?:\d[\d,]*(?:\.\d+)?|\.\d+)")


def _fold_text(s):
    return " ".join(str(s or "").split()).casefold()


def _netloc_of(value):
    v = str(value or "").strip().split("#", 1)[0]
    if "://" in v:
        return urllib.parse.urlsplit(v).netloc.lower()
    return v.split("/", 1)[0].lower()


def _host_key(value):
    """(exact host with one leading www. removed, explicit port), ignoring credentials. Subdomains are separate
    sites: a.github.io and b.github.io must never share evidence or grounding provenance."""
    netloc = _netloc_of(value).rsplit("@", 1)[-1]
    if netloc.startswith("[") and "]" in netloc:  # IPv6 literal
        host, rest = netloc[1:].split("]", 1)
        port = rest[1:] if rest.startswith(":") else ""
    elif ":" in netloc:
        host, port = netloc.rsplit(":", 1)
    else:
        host, port = netloc, ""
    host = host.rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    return host, port


def _allowed_host():
    env = __import__("os").environ
    host = str(env.get("ATLAS_ALLOWED_HOST") or "").strip()
    if host:
        return host
    try:
        params = json.loads(env.get("ATLAS_PARAMS") or "{}")
    except Exception:
        return ""
    return str(params.get("__atlas_allowed_host") or "").strip() if isinstance(params, dict) else ""


def _url_on_allowed_host(url):
    p = urllib.parse.urlsplit(str(url or ""))
    if p.scheme not in ("http", "https") or not p.netloc:
        return False
    allowed = _allowed_host()
    return bool(allowed) and _host_key(p.netloc) == _host_key(allowed)


def _login_url(url):
    """Login routes are a path property: a next=/login query parameter is not a login page, and a fragment is not a route."""
    return bool(LOGIN_PATH_RX.search(urllib.parse.urlsplit(str(url or "")).path))


def _login_page(page, url):
    if _login_url(url):
        return True
    return bool(ev(page, PASSWORD_VISIBLE_JS))


def _quote_match_spans(normalized_quote, text):
    """Non-overlapping folded-text match spans with independent numeric/word edges protected. Bare '1' is not
    inside '1,234', unsigned '25' is not inside '-$25', and a word-starting quote such as 'Total 1' still gets
    numeric protection at its right edge."""
    q = _fold_text(normalized_quote)
    if not q:
        return []
    folded = _fold_text(text)
    signs = "+-\u2212\u2013"
    currency = "£$€¥"

    def word_char(ch):
        return ch == "_" or ch.isalnum()

    def left_ok(start):
        if start == 0:
            return True
        first, prev = q[0], folded[start - 1]
        numeric_edge = first.isdigit() or first == "." or first in signs or first in currency
        if numeric_edge:
            if word_char(prev) or prev in signs or prev in currency:
                return False
            if (first.isdigit() or first == ".") and prev in ".,":
                return False
            return True
        return not (word_char(first) and word_char(prev))

    def right_ok(end):
        if end >= len(folded):
            return True
        last, nxt = q[-1], folded[end]
        if last.isdigit():
            if nxt.isdigit():
                return False
            if nxt in ".," and end + 1 < len(folded) and folded[end + 1].isdigit():
                return False
        if word_char(last) and word_char(nxt):
            return False
        return True

    spans = []
    pos = 0
    while pos <= len(folded) - len(q):
        start = folded.find(q, pos)
        if start < 0:
            break
        end = start + len(q)
        if left_ok(start) and right_ok(end):
            spans.append((start, end))
            pos = end
        else:
            pos = start + 1
    return spans


def _quote_occurrences(normalized_quote, text):
    """Count non-overlapping folded-text occurrences with numeric/word edges protected."""
    return len(_quote_match_spans(normalized_quote, text))


def _evidence_json_copy(value):
    try:
        return json.loads(json.dumps(value))  # detached: later script mutation cannot rewrite evidence
    except (TypeError, ValueError):
        raise ValueError("EVIDENCE_VALUE_NOT_JSON")


def record_evidence(page, label: str, quote: str, value=None):
    """Placeholder replaced by run_in_browser with the active run's closure-bound recorder."""
    raise RuntimeError("EVIDENCE_RUNTIME_INACTIVE")


def computed_answer(op: str, items=None, *, unit: str = "", precision: int = 2):
    """Placeholder replaced by run_in_browser with the active run's closure-bound computation."""
    raise RuntimeError("EVIDENCE_RUNTIME_INACTIVE")


def _make_evidence_runtime(active_page, visit):
    """Evidence ledger private to one run_in_browser call. The ledger itself never leaves this closure during
    the run: scripts receive only integer indices, and both public functions close over the real Playwright page."""
    items = []
    visit_states = {}
    computation = None

    def pack_quotes(quotes, page_text):
        """One boundary-checked, non-overlapping span per quote in the current snapshot, with a hard search cap."""
        cache = {}
        occurrence_sets = []
        for q in quotes:
            if q not in cache:
                cache[q] = _quote_match_spans(q, page_text)
            spans = cache[q]
            if not spans:
                return None
            occurrence_sets.append(spans)
        order = sorted(range(len(quotes)), key=lambda i: (len(occurrence_sets[i]), -len(quotes[i])))
        chosen = [None] * len(quotes)
        used = []
        states = 0
        exhausted = False
        max_states = 4096

        def search(pos):
            nonlocal states, exhausted
            if exhausted:
                return False
            if pos == len(order):
                return True
            if states >= max_states:
                exhausted = True
                return False
            states += 1
            idx = order[pos]
            for span in occurrence_sets[idx]:
                if not all(span[1] <= start or span[0] >= end for start, end in used):
                    continue
                chosen[idx] = span
                used.append(span)
                if search(pos + 1):
                    return True
                used.pop()
                chosen[idx] = None
                if exhausted:
                    return False
            return False

        return chosen if search(0) else None

    def record(page, label: str, quote: str, value=None):
        """Verify `quote` is live text on the current allowed page, record it, and return its evidence index.
        `value` is audit metadata only: arithmetic is always re-parsed from the verified quote."""
        if page is not active_page:
            raise ValueError("UNTRUSTED_PAGE_OBJECT")
        if not isinstance(label, str) or not label.strip() or len(label.strip()) > EVIDENCE_MAX_LABEL_CHARS:
            raise ValueError("EVIDENCE_LABEL_INVALID")
        if not isinstance(quote, str) or not quote.strip():
            raise ValueError("EVIDENCE_QUOTE_EMPTY")
        quote = quote.strip()
        if len(quote) > EVIDENCE_MAX_QUOTE_CHARS:
            raise ValueError("EVIDENCE_QUOTE_TOO_LONG")
        value_copy = _evidence_json_copy(value)
        url = str(page.url or "")
        if not _url_on_allowed_host(url):
            raise ValueError("EVIDENCE_HOST_NOT_ALLOWED")
        if _login_page(page, url):
            raise ValueError("EVIDENCE_LOGIN_PAGE")
        d = ev(page, PAGE_TEXT_JS)
        if str(page.url or "") != url:
            raise ValueError("EVIDENCE_PAGE_MOVED")
        NL = chr(10)
        heads = NL.join(" ".join(h.split()) for h in d.get("headings") or [] if h.strip())
        body = d.get("text", "")
        text = ((heads + NL + body) if heads and body.strip() else (heads or body))[:200000]
        live_text = d.get("all_text") or text  # count the DOM once: headings are already part of document.body
        normalized = _fold_text(quote)
        page_text = _fold_text(live_text)
        matches = _quote_match_spans(normalized, page_text)
        if not matches:
            raise ValueError("EVIDENCE_NOT_ON_PAGE")
        if len(items) >= EVIDENCE_MAX_ITEMS:
            raise ValueError("EVIDENCE_TOO_MANY")
        visit_key = (url, visit["value"])
        state = visit_states.get(visit_key)
        if state is None:
            state = {"initial_text": page_text, "last_text": page_text, "visit_quotes": [], "spans": []}
            visit_states[visit_key] = state
        if page_text == state["last_text"]:
            used = state["spans"]
            chosen = next((span for span in matches
                           if all(span[1] <= start or span[0] >= end for start, end in used)), None)
            if chosen is None:
                same_quote = sum(1 for q in state["visit_quotes"] if q == normalized)
                if same_quote >= len(matches):
                    raise ValueError("EVIDENCE_OCCURRENCE_EXHAUSTED")
                raise ValueError("EVIDENCE_ALREADY_CONSUMED")
            state["visit_quotes"].append(normalized)
            state["spans"].append(chosen)
        else:
            quotes = state["visit_quotes"] + [normalized]
            packed = pack_quotes(quotes, page_text)
            if packed is None:
                raise ValueError("EVIDENCE_PAGE_CHANGED")
            state["visit_quotes"].append(normalized)
            state["spans"] = packed
            state["last_text"] = page_text
        label = label.strip()
        label_verified = bool(_quote_occurrences(label, live_text))
        items.append({"label": label, "quote": quote, "value": value_copy, "url": url,
                      "label_verified": label_verified})
        return len(items) - 1

    def compute(op: str, indices=None, *, unit: str = "", precision: int = 2):
        """Compute from runtime-verified evidence indices and return the exact trusted rendering."""
        nonlocal computation
        if computation is not None:
            raise ValueError("COMPUTATION_ALREADY_RECORDED")
        if indices is None:
            indices = list(range(len(items)))
        elif isinstance(indices, int) and not isinstance(indices, bool):
            indices = [indices]
        elif isinstance(indices, (list, tuple)) and all(isinstance(i, int) and not isinstance(i, bool) for i in indices):
            indices = list(indices)
        else:
            raise ValueError("COMPUTATION_ITEMS_INVALID")
        if not indices or len(set(indices)) != len(indices) or any(i < 0 or i >= len(items) for i in indices):
            raise ValueError("COMPUTATION_ITEMS_INVALID")
        entries = [dict(items[i]) for i in indices]
        formatted, computed_value = _compute_operation(op, entries, unit=unit, precision=precision)
        canonical_op = {"mean": "avg"}.get(str(op or "").strip().lower(), str(op or "").strip().lower())
        computation = {"op": canonical_op, "evidence_indices": indices, "computed_value": computed_value,
                       "formatted": formatted, "unit": unit.strip() if isinstance(unit, str) else unit,
                       "precision": precision}
        return formatted

    def finish():
        """Run boundary: hand out detached copies of the private ledger, then empty it."""
        nonlocal computation
        out_items = json.loads(json.dumps(items))
        out_computation = json.loads(json.dumps(computation)) if computation is not None else None
        items.clear()
        visit_states.clear()
        computation = None
        return out_items, out_computation

    return record, compute, finish


def _parse_evidence_number(entry):
    from fractions import Fraction
    q = str((entry or {}).get("quote") or "").replace("\u2212", "-")
    matches = list(NUMERIC_RX.finditer(q))
    if not matches:
        raise ValueError(f"COMPUTATION_NO_NUMBER: {q[:80]!r}")
    if len(matches) != 1:
        raise ValueError("AMBIGUOUS_NUMERIC_QUOTE")
    m = matches[0]
    prefix = q[:m.start()]
    negative = bool(re.search(r"-\s*(?:[$£€¥]\s*)?$", prefix) or re.search(r"[$£€¥]\s*-\s*$", prefix))
    token = m.group(0)
    if "," in token and not re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", token):
        raise ValueError(f"COMPUTATION_BAD_NUMBER: {q[:80]!r}")
    try:
        n = Fraction(token.replace(",", ""))
    except (ValueError, ZeroDivisionError):
        raise ValueError(f"COMPUTATION_BAD_NUMBER: {q[:80]!r}")
    return -n if negative else n


def _decimal_text(x):
    """Exact decimal text for a Fraction with a terminating decimal expansion; exact numerator/denominator
    text otherwise. Arithmetic before this point never rounds."""
    from fractions import Fraction
    x = x if isinstance(x, Fraction) else Fraction(x)
    den = x.denominator
    twos = fives = 0
    while den % 2 == 0:
        den //= 2
        twos += 1
    while den % 5 == 0:
        den //= 5
        fives += 1
    if den != 1:
        return f"{x.numerator}/{x.denominator}"
    places = max(twos, fives)
    scaled = abs(x.numerator) * (2 ** (places - twos)) * (5 ** (places - fives))
    digits = str(scaled).zfill(places + 1)
    whole = digits[:-places] if places else digits
    frac = digits[-places:].rstrip("0") if places else ""
    sign = "-" if x.numerator < 0 else ""
    return sign + whole + (("." + frac) if frac else "")


def _rounded_decimal(x, precision):
    """ROUND_HALF_EVEN fixed-point text at `precision` places, rounded exactly on the Fraction and rendered with
    arbitrary-precision integer decimal expansion (no Decimal precision cap)."""
    from fractions import Fraction
    x = x if isinstance(x, Fraction) else Fraction(x)
    scale = 10 ** precision
    q, r = divmod(abs(x.numerator) * scale, x.denominator)
    twice = 2 * r
    if twice > x.denominator or (twice == x.denominator and q % 2):
        q += 1
    digits = str(q)
    if precision:
        digits = digits.zfill(precision + 1)
        whole, frac = digits[:-precision], digits[-precision:]
    else:
        whole, frac = digits, ""
    sign = "-" if x.numerator < 0 else ""
    return sign + whole + (("." + frac) if precision else "")


def _format_decimal(d, precision):
    return _rounded_decimal(d, precision)


def _with_unit(number_text, unit):
    if not unit:
        return number_text
    if unit in {"$", "£", "€", "¥"}:
        return f"-{unit}{number_text[1:]}" if number_text.startswith("-") else f"{unit}{number_text}"
    if unit == "%":
        return f"{number_text}%"
    return f"{number_text} {unit}"


def _operand_name(item, value_text):
    """A label may appear in an answer only when capture verified that exact label on the same page; otherwise
    the trusted rendering falls back to the exact numeric value."""
    return item["label"] if item.get("label_verified") is True else value_text


def _compute_operation(op, entries, *, unit="", precision=2):
    """Pure deterministic computation over verified evidence entries. Also used by scriptgen's defense-in-depth
    re-check; scripts reach it only through computed_answer(), which writes the runtime-owned audit record."""
    from fractions import Fraction
    op = {"mean": "avg"}.get(str(op or "").strip().lower(), str(op or "").strip().lower())
    if op not in {"count", "sum", "avg", "min", "max", "diff", "compare"}:
        raise ValueError(f"COMPUTATION_OP_INVALID: {op!r}")
    if not isinstance(unit, str) or unit.strip() not in UNIT_ALLOWLIST:
        raise ValueError("COMPUTATION_UNIT_INVALID")
    unit = unit.strip()
    if isinstance(precision, bool) or not isinstance(precision, int) or not 0 <= precision <= 8:
        raise ValueError("COMPUTATION_PRECISION_INVALID")
    items = list(entries or [])
    if not items:
        raise ValueError("COMPUTATION_NO_EVIDENCE")
    for it in items:
        if not isinstance(it, dict) or not isinstance(it.get("quote"), str) or not it["quote"].strip() \
                or not isinstance(it.get("label"), str) or not it["label"].strip():
            raise ValueError("COMPUTATION_EVIDENCE_INVALID")
    nums = [_parse_evidence_number(it) for it in items] if op != "count" else []
    count = str(len(items))

    if op == "count":
        return _with_unit(count, unit), len(items)
    total = sum(nums, Fraction(0))
    if op == "sum":
        raw = _decimal_text(total)
        value = _format_decimal(total, precision)
        return _with_unit(value, unit), raw
    if op == "avg":
        mean = total / len(nums)
        raw = _decimal_text(mean)
        value = _format_decimal(mean, precision)
        return _with_unit(value, unit), raw
    if op in ("min", "max"):
        pos = (min if op == "min" else max)(range(len(items)), key=lambda i: (nums[i], -i if op == "max" else i))
        item = items[pos]
        raw = _decimal_text(nums[pos])
        value = _format_decimal(nums[pos], precision)
        value_text = _with_unit(value, unit)
        default = f"{item['label']}: {value_text}" if item.get("label_verified") is True else value_text
        computed = {"label": item["label"], "value": raw}
        return default, computed
    if len(items) != 2:
        raise ValueError(f"COMPUTATION_NEEDS_TWO: {op}")
    a, b = nums
    first, second = items
    diff = abs(a - b)
    raw_diff = _decimal_text(diff)
    diff_value = _format_decimal(diff, precision)
    diff_text = _with_unit(diff_value, unit)
    raw_a, raw_b = _decimal_text(a), _decimal_text(b)
    if op == "diff":
        return diff_text, raw_diff
    lower_pos = 0 if a <= b else 1
    higher_pos = 1 - lower_pos
    lower, higher = items[lower_pos], items[higher_pos]
    lower_value = _with_unit(_format_decimal((a, b)[lower_pos], precision), unit)
    higher_value = _with_unit(_format_decimal((a, b)[higher_pos], precision), unit)
    equal = a == b
    computed = {"first_label": first["label"], "first_value": raw_a,
                "second_label": second["label"], "second_value": raw_b,
                "lower_label": lower["label"], "higher_label": higher["label"],
                "difference": raw_diff, "equal": equal}
    default = (f"The two values are equal at {_with_unit(_format_decimal(a, precision), unit)}" if equal
               else f"{_operand_name(lower, lower_value)} is lower than {_operand_name(higher, higher_value)} "
                    f"by {diff_text}")
    return default, computed


def main(run):
    from playwright.sync_api import sync_playwright
    t0 = time.perf_counter()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        out = run_in_browser(browser, run)
        browser.close()
    out["run_s"] = round(time.perf_counter() - t0, 2)
    print("ATLAS_RESULT " + json.dumps(out))


# Runtime safety net (every run, incl. 0-call replays): a click on, or a form submit by, a control whose label
# confirms a booking/order/payment or checks out is cancelled before the page sees it, and the run fails.
COMMIT_GUARD_JS = r"""(() => {
  const RX = /(^|[^a-z])(confirm[\s_-]*(and|&)[\s_-]*pay|confirm[\s_-]+(my[\s_-]+)?(booking|reservation|order|purchase|payment)|complete[\s_-]+(my[\s_-]+)?(booking|reservation|order|purchase|payment)|place[\s_-]+(my[\s_-]+)?(order|booking)|purchase|pay[\s_-]+now|pay[\s_-]+[£$€]\s?\d|buy[\s_-]+now|(proceed|continue|go)[\s_-]+to[\s_-]+(checkout|check out|payment)|check[\s-]?out(?![\s-]*(date|day|time|from|on|in)\b)|submit[\s_-]+(order|booking|reservation|payment)|delete[\s_-]+(my[\s_-]+)?account|transfer[\s_-]+(funds|money)|book[\s_-]+(now|a[\s_-]+(room|flight|table|ticket|trip|stay|slot|appointment|car|hotel)|this|it|room|flight|table|ticket|trip|stay|appointment|slot|online)|reserve)([^a-z]|$)/i;
  const EXACT = /^\W*(confirm|pay|book|reserve)\W*$/i;
  const norm = (x) => (typeof x === 'string' ? x : '').replace(/\s+/g, ' ').trim().slice(0, 200);
  const hit = (c) => {
    const root = c.getRootNode();
    const labelled = norm(c.getAttribute('aria-labelledby')).split(/\s+/)
      .map((id) => root.getElementById(id)?.textContent || '').join(' ');
    for (const x of [c.innerText, c.value, c.getAttribute('aria-label'), labelled, c.getAttribute('title'), c.getAttribute('alt')]) {
      const t = norm(x);
      if (t && (RX.test(t) || EXACT.test(t))) return t;
    }
    return null;
  };
  const commit = (e) => {
    const c = e && e.closest && e.closest('button, a, [role=button], input[type=submit], input[type=button], input[type=image]');
    return c ? hit(c) : null;
  };
  const stop = (ev, t) => { ev.preventDefault(); ev.stopImmediatePropagation();
    try { window.__atlasCommitBlocked(t); } catch (e) {} };
  window.addEventListener('click', (ev) => { const t = commit(ev.target); if (t) stop(ev, t); }, true);
  window.addEventListener('submit', (ev) => {  // Enter / requestSubmit(): no submitter -> the form's default button
    const f = ev.target;
    const s = ev.submitter || (f && f.querySelector && f.querySelector('button:not([type=button]):not([type=reset]), input[type=submit], input[type=image]'));
    const t = commit(s);
    if (t) stop(ev, t);
  }, true);
})();"""


# --- Human-confirmed actions ----------------------------------------------------------------------------
# A write is approved for exactly one live page state, exactly one target and exactly one use. The Playwright
# wrappers below ask synchronously before click/submit/password-fill; this DOM listener and the network route are
# backstops for scripts that try to bypass them through page JavaScript.
ACTION_GUARD_JS = r"""(() => {
  if (window.__atlasActionGuardInstalled) return;
  Object.defineProperty(window, '__atlasActionGuardInstalled', {value: true, writable: false, configurable: false});
  const SECRET = '__ATLAS_ACTION_SECRET__';
  if (!window.__atlasPageStateEpoch) {
    Object.defineProperty(window, '__atlasPageStateEpoch', {value: Math.random().toString(36).slice(2) + ':' + Date.now(),
      writable: false, configurable: false});
  }
  const reportBlocked = window.__atlasActionBlocked;
  const reportSubmitted = window.__atlasActionSubmitted;
  let armed = null;
  const norm = (x) => (typeof x === 'string' ? x : '').replace(/\s+/g, ' ').trim().slice(0, 200);
  const fold = (x) => norm(x).toLowerCase().replace(/[^a-z0-9]+/g, ' ').replace(/\s+/g, ' ').trim();
  const LOGIN = /(^|\s)(log in|login|sign in|signin)(\s|$)/;
  const ADD = /(^|\s)add (to )?(the )?(cart|basket|bag)(\s|$)/;
  const UPDATE = /(^|\s)(update (shopping )?cart|apply quantity|remove from cart)(\s|$)/;
  const CONTROL = 'button, a, [role=button], input[type=submit], input[type=button], input[type=image]';
  const vis = (e) => { const r = e && e.getBoundingClientRect(); const cs = e && getComputedStyle(e);
    return !!r && r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none'; };
  const labelOf = (c) => {
    if (!c) return '';
    const root = c.getRootNode() || document;
    const labelled = norm((c.getAttribute('aria-labelledby') || '').split(/\s+/)
      .map((id) => root.getElementById(id)?.textContent || '').join(' '));
    const type = String(c.type || '').toLowerCase();
    const passwordish = type === 'password' || /pass(word|wd|code)?|\bpw\b/i.test((c.name || '') + ' ' + (c.id || ''));
    const pieces = passwordish
      ? [c.innerText, c.getAttribute('aria-label'), labelled, c.getAttribute('title'), c.getAttribute('alt'),
         c.getAttribute('placeholder'), c.name, 'Password']
      : [c.innerText, c.value, c.getAttribute('aria-label'), labelled, c.getAttribute('title'), c.getAttribute('alt')];
    for (const x of pieces) {
      const t = norm(x);
      if (t) return t;
    }
    return '';
  };
  const isSubmit = (c) => {
    if (!c) return false;
    const tag = c.tagName ? c.tagName.toLowerCase() : '';
    if (tag === 'button') return !['button', 'reset'].includes((c.getAttribute('type') || 'submit').toLowerCase());
    return tag === 'input' && ['submit', 'image'].includes((c.type || '').toLowerCase());
  };
  const formActionOf = (form, submitter) => {
    const explicit = submitter && submitter.hasAttribute && submitter.hasAttribute('formaction')
      ? submitter.getAttribute('formaction') : '';
    const raw = explicit || (form ? (form.getAttribute('action') || form.action || '') : '');
    try { return raw ? new URL(raw, location.href).href : ''; } catch (e) { return raw || ''; }
  };
  const analyze = (el, submitter) => {
    const c = el && el.closest ? el.closest(CONTROL) : null;
    const form = (el && el.closest && el.closest('form')) || (c && c.form) || (el && el.form) || null;
    const s = submitter || (isSubmit(c) ? c : null) ||
      (form && form.querySelector && form.querySelector('button:not([type=button]):not([type=reset]), input[type=submit], input[type=image]'));
    const method = (((s && s.getAttribute('formmethod')) || (form && form.getAttribute('method')) || 'get') + '').toLowerCase();
    const formAction = formActionOf(form, s);
    const bits = [labelOf(c), labelOf(s), c && c.id, c && c.name, s && s.id, s && s.name,
      c && c.getAttribute('href'), formAction].map(fold).filter(Boolean).join(' ');
    const targetType = (el && el.type ? String(el.type) : '').toLowerCase();
    const hasPassword = targetType === 'password' || !!(form && form.querySelector('input[type=password]'));
    const submitLike = isSubmit(c) || isSubmit(submitter);
    const login = LOGIN.test(bits) || (submitLike && (hasPassword || /(^|\/)(log-?in|sign[-_]?in|signin|login|auth|sso)(\/|$|\?|\.)/i.test(location.pathname)));
    const kind = login ? 'login' : ADD.test(bits) ? 'cart_add' : UPDATE.test(bits) ? 'cart_update'
      : (submitLike || !!submitter) && method !== 'get' ? 'form_submit' : (hasPassword && targetType === 'password' ? 'login' : '');
    return {kind, label: labelOf(c) || labelOf(s), formAction};
  };
  const sameTarget = (target, submitter) => {
    if (!armed) return false;
    if (target && (target === armed.element || target === armed.control || target === armed.submitter)) return true;
    const c = target && target.closest ? target.closest(CONTROL) : null;
    if (c && (c === armed.control || c === armed.element || c === armed.submitter)) return true;
    if (!submitter && target && target.tagName === 'FORM' && document.activeElement === armed.element && armed.element.form === target) return true;
    return !!(submitter && (submitter === armed.control || submitter === armed.element || submitter === armed.submitter));
  };
  const consume = (ev, info) => {
    if (!armed || info.kind !== armed.spec.action_kind) return false;
    if (!sameTarget(ev.target, ev.submitter || null)) return false;
    if ((info.formAction || '') !== (armed.spec.form_action || '')) return false;
    const nonce = armed.spec.nonce;
    // A submit-button click is only the first half of one operation: activation dispatch delivers the submit
    // event next. Keep the exact capability for that paired submit; consume AJAX/plain clicks immediately.
    if (!(ev.type === 'click' && info.formAction)) armed = null;
    if (ev.type === 'submit') {
      try { reportSubmitted && reportSubmitted(JSON.stringify({nonce, kind: info.kind || '', formAction: info.formAction || ''})); } catch (e) {}
    }
    return true;
  };
  const stop = (ev, info) => {
    ev.preventDefault();
    ev.stopImmediatePropagation();
    try {
      const detail = {kind: info.kind || 'write', label: info.label || '', url: location.href, formAction: info.formAction || '',
        expectedKind: armed && armed.spec ? armed.spec.action_kind : '', expectedFormAction: armed && armed.spec ? armed.spec.form_action : ''};
      reportBlocked && reportBlocked(JSON.stringify(detail));
    } catch (e) {}
  };
  Object.defineProperty(window, '__atlasActionArm', {value: (spec, element) => {
    if (!spec || spec.secret !== SECRET || !element) return false;
    const control = element.closest ? element.closest(CONTROL) : null;
    const form = (element.closest && element.closest('form')) || (control && control.form) || element.form || null;
    const submitter = (isSubmit(control) ? control : null) ||
      (form && form.querySelector && form.querySelector('button:not([type=button]):not([type=reset]), input[type=submit], input[type=image]'));
    armed = {spec, element, control: control || element, submitter: submitter || null, form};
    return true;
  }, writable: false, configurable: false});
  Object.defineProperty(window, '__atlasActionClear', {value: (spec) => {
    if (spec && spec.secret === SECRET && armed && armed.spec.nonce === spec.nonce) armed = null;
    return true;
  }, writable: false, configurable: false});
  window.addEventListener('click', (ev) => {
    const info = analyze(ev.target, null);
    if (!info.kind || !vis(ev.target) || consume(ev, info)) return;
    stop(ev, info);
  }, true);
  window.addEventListener('submit', (ev) => {
    const f = ev.target;
    const s = ev.submitter || (f && f.querySelector && f.querySelector('button:not([type=button]):not([type=reset]), input[type=submit], input[type=image]'));
    const info = analyze(s || f, s);
    if (!info.kind || consume(ev, info)) return;
    stop(ev, info);
  }, true);
})();"""


def _action_norm(value) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()


COMMIT_ACTION_RX = re.compile(
    r"(?<![a-z0-9])(confirm(?: and | & )?pay|confirm(?: my)? (?:booking|reservation|order|purchase|payment)|"
    r"complete(?: my)? (?:booking|reservation|order|purchase|payment)|place(?: my)? (?:order|booking)|purchase|"
    r"pay(?: now| \d| \$?\d)|buy now|(?:proceed|continue|go) to (?:checkout|check out|payment)|"
    r"(?:checkout|check out)(?!\s*(?:date|day|time|from|on|in)\b)|submit (?:order|booking|reservation|payment)|"
    r"delete(?:\s+(?:my|your|this|that|the))?(?:\s+(?:account|profile|user|item|order|booking|reservation))?"
    r"|transfer(?: (?:funds|money))?|book (?:now|a (?:room|flight|table|ticket|trip|stay|slot|appointment|car|hotel)|"
    r"this|it|room|flight|table|ticket|trip|stay|appointment|slot|online)|reserve)(?![a-z0-9])")
COMMIT_EXACT_LABELS = {"confirm", "pay", "book", "reserve", "delete", "order", "purchase", "checkout", "transfer"}
LOGIN_LABEL_RX = re.compile(r"(?<![a-z0-9])(?:log in|login|sign in|signin)(?![a-z0-9])")
CART_ADD_RX = re.compile(r"(?<![a-z0-9])add(?: to)?(?: the)? (?:cart|basket|bag)(?![a-z0-9])")
CART_UPDATE_RX = re.compile(r"(?<![a-z0-9])(?:update(?: shopping)? cart|apply quantity|remove from cart)(?![a-z0-9])")
CART_ADD_URL_RX = re.compile(
    r"(?i)(?:/(?:cart|basket|bag)/(?:add|insert)|/add[-_ ]?(?:to[-_ ]?)?(?:cart|basket|bag)|/addproducttocart)")
CART_UPDATE_URL_RX = re.compile(r"(?i)/(?:cart|basket|bag)/(?:update|change|remove|qty|quantity)")
CART_CONTEXT_RX = re.compile(r"(?<![a-z0-9])(?:cart|basket|bag)(?![a-z0-9])")
THIRD_PARTY_BEACON_HOST_RX = re.compile(
    r"(?i)(?:^|\.)(?:google-analytics\.com|googletagmanager\.com|doubleclick\.net|googlesyndication\.com|"
    r"googleadservices\.com|fundingchoicesmessages\.google\.com|adtrafficquality\.google|termly\.io|"
    r"cookiebot\.com|cookielaw\.org|onetrust\.com|sentry\.io|hotjar\.com|clarity\.ms|cloudflareinsights\.com|"
    r"segment\.io|mixpanel\.com|amplitude\.com|plausible\.io|bat\.bing\.com|connect\.facebook\.net|"
    r"px\.ads\.linkedin\.com)$")
THIRD_PARTY_GOOGLE_BEACON_PATH_RX = re.compile(r"(?i)^/(?:rmkt|ccm|pagead|pcs|g/collect|j/collect)(?:/|$|[?])")
MUTATING_GET_URL_RX = re.compile(
    r"(?i)(?:^|/)(?:add(?:[-_ ]?to[-_ ]?)?(?:cart|basket|bag)|addproducttocart"
    r"|(?:cart|basket|bag)/(?:add|remove|delete|update|change|qty|quantity)|log[-_ ]?out)(?:/|$|[?])")
HARD_WRITE_URL_RX = re.compile(
    r"(?i)(?:^|/)(?:pay|payment|check[-_ ]?out|purchase|orders?|place[-_ ]?order|booking|book[-_](?:now|room|flight|table|ticket|appointment|slot|trip|stay)"
    r"|reserve|reservation|transfer|delete)(?:/|$|[?])")
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
ACTION_WINDOW_MS = 750
ACTION_KINDS = {"login", "cart_add", "cart_update", "form_submit", "write"}


class _ActionApprovalRequired(Exception):
    def __init__(self, request):
        self.request = request
        super().__init__("ACTION_APPROVAL_REQUIRED: " + str(request.get("summary") or "human approval required"))


class _ApprovalStateMismatch(Exception):
    pass


ACTION_INSPECT_JS = r"""(el, opts) => {
  opts = opts || {};
  const norm = (x) => (typeof x === 'string' ? x : '').replace(/\s+/g, ' ').trim();
  const vis = (e) => {
    if (!e) return false;
    const r = e.getBoundingClientRect();
    const cs = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none';
  };
  const cls = (e) => typeof e.className === 'string' ? e.className : String((e.className && e.className.baseVal) || '');
  const labelOf = (c) => {
    if (!c) return '';
    const root = c.getRootNode() || document;
    const labelled = norm((c.getAttribute('aria-labelledby') || '').split(/\s+/)
      .map((id) => root.getElementById(id)?.textContent || '').join(' '));
    const type = String(c.type || '').toLowerCase();
    const passwordish = type === 'password' || /pass(word|wd|code)?|pw/i.test((c.name || '') + ' ' + (c.id || ''));
    const pieces = passwordish
      ? [c.innerText, c.getAttribute('aria-label'), labelled, c.getAttribute('title'), c.getAttribute('alt'),
         c.getAttribute('placeholder'), c.name, 'Password']
      : [c.innerText, c.value, c.getAttribute('aria-label'), labelled, c.getAttribute('title'), c.getAttribute('alt')];
    for (const x of pieces) {
      const t = norm(x);
      if (t) return t.slice(0, 200);
    }
    return '';
  };
  const fieldLabel = (x) => {
    const direct = x.labels && x.labels.length ? norm(x.labels[0].innerText) : '';
    const parent = x.closest && x.closest('label');
    return (direct || (parent && norm(parent.innerText)) || x.getAttribute('aria-label') || x.getAttribute('placeholder') || x.name || '').slice(0, 160);
  };
  const isSubmit = (c) => {
    if (!c) return false;
    const tag = c.tagName ? c.tagName.toLowerCase() : '';
    if (tag === 'button') return !['button', 'reset'].includes((c.getAttribute('type') || 'submit').toLowerCase());
    return tag === 'input' && ['submit', 'image'].includes((c.type || '').toLowerCase());
  };
  const desc = (e) => {
    if (!e) return null;
    const tag = (e.tagName || '').toLowerCase();
    let ordinal = -1;
    try { ordinal = [...document.querySelectorAll(tag)].indexOf(e); } catch (err) {}
    const buttonish = tag === 'button' || (tag === 'input' && ['submit', 'button', 'image', 'reset'].includes((e.type || '').toLowerCase()));
    return {
      tag, id: e.id || '', name: e.getAttribute('name') || '', type: (e.type || '').toLowerCase(),
      class: cls(e).trim().slice(0, 160), href: e.href || e.getAttribute('href') || '', role: e.getAttribute('role') || '',
      text: norm(e.innerText).slice(0, 200), aria: e.getAttribute('aria-label') || '', title: e.getAttribute('title') || '',
      alt: e.getAttribute('alt') || '', value: buttonish ? String(e.value || '').slice(0, 120) : '', ordinal,
      disabled: !!e.disabled, onchange: e.getAttribute('onchange') || '',
      options: tag === 'select' ? [...e.options].map((o, index) => ({index, value: o.value || '', label: (o.text || '').trim(),
        selected: !!o.selected, disabled: !!o.disabled})) : [],
    };
  };
  const control = el && el.closest ? el.closest('button, a, [role=button], input[type=submit], input[type=button], input[type=image]') : null;
  const form = (el && el.closest && el.closest('form')) || (control && control.form) || (el && el.form) || null;
  const defaultSubmitter = form && form.querySelector ? form.querySelector('button:not([type=button]):not([type=reset]), input[type=submit], input[type=image]') : null;
  const submitter = isSubmit(control) ? control : null;
  const effectiveSubmitter = submitter || defaultSubmitter;
  const formMethod = ((effectiveSubmitter && effectiveSubmitter.getAttribute('formmethod')) || (form && form.getAttribute('method')) || 'get').toLowerCase();
  const explicitSubmitterAction = effectiveSubmitter && effectiveSubmitter.hasAttribute && effectiveSubmitter.hasAttribute('formaction')
    ? effectiveSubmitter.getAttribute('formaction') : '';
  const rawFormAction = explicitSubmitterAction || (form ? (form.getAttribute('action') || form.action || '') : '');
  let formAction = '';
  try { formAction = rawFormAction ? new URL(rawFormAction, location.href).href : ''; } catch (err) { formAction = rawFormAction || ''; }
  const allForms = [...document.querySelectorAll('form')];
  const targetFormIndex = form ? allForms.indexOf(form) : -1;
  const readFields = (f) => [...(f.elements || [])].filter((x) => ['input', 'select', 'textarea'].includes((x.tagName || '').toLowerCase())).map((x, index) => {
    const tag = (x.tagName || '').toLowerCase();
    const type = (x.type || x.tagName || '').toLowerCase();
    const raw = ['checkbox', 'radio'].includes(type) ? (x.checked ? (x.value || 'on') : '') : String(x.value || '');
    let ordinal = -1;
    try { ordinal = [...document.querySelectorAll(tag)].indexOf(x); } catch (err) {}
    const selectedOptions = tag === 'select' ? [...x.options].filter((o) => o.selected).map((o, optionIndex) => ({
      index: [...x.options].indexOf(o), value: o.value || '', label: (o.text || '').trim(), disabled: !!o.disabled})) : [];
    const out = {index, ordinal, tag, name: x.name || '', type, label: fieldLabel(x), visible: vis(x),
      hidden_type: type === 'hidden', disabled: !!x.disabled, checked: !!x.checked, multiple: !!x.multiple, is_target: x === el};
    if (tag === 'select') {
      out.selected_options = selectedOptions;
      if (x.multiple) out.selected_values = selectedOptions.map((o) => o.value);
    }
    if (type === 'password') out.password_value = raw;
    else out.value = raw;
    return out;
  });
  const forms = allForms.map((f) => ({
    index: allForms.indexOf(f), id: f.id || '', name: f.getAttribute('name') || '', class: cls(f).trim().slice(0, 160),
    action: f.getAttribute('action') || f.action || '', method: (f.getAttribute('method') || 'get').toLowerCase(),
    enctype: (f.getAttribute('enctype') || f.enctype || '').toLowerCase(), fields: readFields(f),
  }));
  const targetForm = forms.find((f) => f.index === targetFormIndex) || null;
  const controlLabel = labelOf(control);
  const submitLabel = labelOf(effectiveSubmitter);
  const targetLabel = controlLabel || labelOf(el) || submitLabel;
  const bits = [targetLabel, controlLabel, submitLabel, control && control.id, control && control.name,
    effectiveSubmitter && effectiveSubmitter.id, effectiveSubmitter && effectiveSubmitter.name,
    control && control.getAttribute('href'), formAction, form && form.id, form && form.getAttribute('name')]
    .filter(Boolean).map(String);
  const bodyText = document.body ? (document.body.innerText || '') : (document.documentElement ? (document.documentElement.innerText || '') : '');
  return {
    url: location.href, title: document.title || '', text: norm(bodyText).slice(0, 200000),
    target: desc(el), control: desc(control), submitter: desc(effectiveSubmitter), target_identity: {element: desc(el), control: desc(control), submitter: desc(effectiveSubmitter)},
    target_label: targetLabel, control_label: controlLabel, submit_label: submitLabel, match_texts: bits,
    click_submits: !!submitter, form_present: !!form, form_index: targetFormIndex, form_action: formAction,
    form_method: formMethod || 'get', form_enctype: (form && (form.getAttribute('enctype') || form.enctype) || '').toLowerCase(),
    form_has_password: !!(form && form.querySelector('input[type=password]')),
    target_type: ((el && el.type) || '').toLowerCase(), forms, target_form_fields: targetForm ? targetForm.fields : [],
  };
}"""


def _canonical_sha(value) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return __import__("hashlib").sha256(payload.encode("utf-8")).hexdigest()


def _sha256_text(value: str) -> str:
    return __import__("hashlib").sha256(str(value).encode("utf-8")).hexdigest()


def _redacted_value(value: str) -> dict:
    text = str(value or "")
    return {"redacted": True, "length": len(text), "sha256": _sha256_text(text)}


PASSWORD_FIELD_RX = re.compile(r"(?i)(?:pass(?:word|wd|code)?|\bpw\b|credential|secret)")


def _bounded_network_preview(value):
    if isinstance(value, str) and len(value) > 200:
        return value[:200] + f"...[length={len(value)}]"
    return value


def _redact_network_json(value):
    """JSON body preview with password-like object keys and their values removed, but lengths/hashes kept."""
    if isinstance(value, dict):
        out = {}
        for key, item in list(value.items())[:50]:
            name = str(key)
            if PASSWORD_FIELD_RX.search(name):
                out["<redacted password-like field>"] = _redacted_value(json.dumps(item, ensure_ascii=False)
                                                                       if isinstance(item, (dict, list)) else item)
            else:
                out[name] = _redact_network_json(item)
        if len(value) > 50:
            out["<truncated>"] = {"keys": len(value)}
        return out
    if isinstance(value, list):
        out = [_redact_network_json(item) for item in value[:20]]
        if len(value) > 20:
            out.append({"<truncated>": len(value)})
        return out
    return _bounded_network_preview(value)


def _sha256_bytes(value: bytes) -> str:
    return __import__("hashlib").sha256(bytes(value)).hexdigest()


def _content_type_base(content_type) -> str:
    return str(content_type or "").split(";", 1)[0].strip().lower()[:120]


def _request_post_data_bytes(request) -> bytes:
    """The exact request body bytes; text decoding is only a fallback for older Playwright objects."""
    try:
        raw = request.post_data_buffer
    except Exception:  # noqa: BLE001
        raw = None
    if raw is not None:
        return bytes(raw)
    try:
        return (request.post_data or "").encode("utf-8")
    except Exception as e:  # noqa: BLE001 - never silently identify an unreadable body as an empty one
        raise RuntimeError("unreadable request body") from e


def _decode_utf8(raw: bytes) -> str | None:
    try:
        return bytes(raw).decode("utf-8")
    except (UnicodeDecodeError, ValueError):
        return None


def _urlencoded_field_pairs(raw: bytes):
    text = _decode_utf8(raw)
    if text is None:
        return None
    try:
        return [(str(name), str(value)) for name, value in urllib.parse.parse_qsl(text, keep_blank_values=True)]
    except Exception:  # noqa: BLE001
        return None


def _multipart_field_pairs(raw: bytes, content_type: str):
    """Parse text multipart form fields for comparison only; file parts are unsupported, never ignored."""
    if "boundary=" not in str(content_type or "").lower():
        return None, True
    try:
        email = __import__("email")
        head = ("Content-Type: " + str(content_type) + "\r\nMIME-Version: 1.0\r\n\r\n").encode("utf-8")
        msg = email.message_from_bytes(head + bytes(raw))
    except Exception:  # noqa: BLE001
        return None, True
    if not msg.is_multipart():
        return None, True
    pairs = []
    try:
        for part in msg.get_payload():
            name = part.get_param("name", header="content-disposition")
            if not name:
                continue
            if part.get_filename() not in (None, ""):
                return None, True
            payload = part.get_payload(decode=True)
            text = _decode_utf8(payload or b"")
            if text is None:
                return None, True
            pairs.append((str(name), text))
    except Exception:  # noqa: BLE001
        return None, True
    return pairs, False


def _request_form_pairs(raw: bytes, content_type: str):
    """(name, value) pairs for urlencoded/multipart bodies, or (None, True) when comparison is impossible."""
    base = _content_type_base(content_type)
    if base == "application/x-www-form-urlencoded":
        pairs = _urlencoded_field_pairs(raw)
        return (pairs, pairs is None)
    if base == "multipart/form-data":
        return _multipart_field_pairs(raw, str(content_type or ""))
    if not base and raw:
        text = _decode_utf8(raw)
        if text is not None and "=" in text and not re.search(r"(?i)multipart/|\r\n--", text):
            pairs = _urlencoded_field_pairs(raw)
            return (pairs, pairs is None)
    if not raw:
        return [], False
    return None, True


def _approved_form_pairs(fields, submitter=None) -> dict:
    """Successful HTML form controls approved on screen, as raw in-memory pairs (never serialized)."""
    pairs = []
    unsupported = False
    for field in fields or []:
        if not isinstance(field, dict) or field.get("disabled"):
            continue
        name = str(field.get("name") or "")
        if not name:
            continue
        tag = str(field.get("tag") or "").lower()
        typ = str(field.get("type") or tag).lower()
        if typ in {"submit", "button", "reset", "image"}:
            continue
        if typ == "file":
            unsupported = True
            continue
        if typ in {"checkbox", "radio"}:
            if field.get("checked") is True:
                pairs.append((name, str(field.get("value") or "on")))
            continue
        if tag == "select":
            proposals = field.get("proposed_value")
            if proposals:
                if any("value" not in p for p in proposals if isinstance(p, dict)):
                    unsupported = True
                    continue
                pairs.extend((name, str(p.get("value") or "")) for p in proposals if isinstance(p, dict))
                continue
            if field.get("multiple"):
                values = field.get("selected_values")
                if values is None:
                    values = [o.get("value") for o in field.get("selected_options") or [] if not o.get("disabled")]
                pairs.extend((name, str(value or "")) for value in values or [])
                continue
        value = field.get("password_value") if "password_value" in field else field.get("value", "")
        pairs.append((name, str(value or "")))
    submitter_pair = None
    if isinstance(submitter, dict):
        name = str(submitter.get("name") or "")
        typ = str(submitter.get("type") or "").lower()
        if name and typ == "image":
            unsupported = True
        elif name:
            submitter_pair = (name, str(submitter.get("value") or ""))
    return {"pairs": pairs, "submitter": submitter_pair, "unsupported": unsupported}


def _form_body_matches(approved: dict, raw: bytes, content_type: str) -> bool:
    if not approved or approved.get("unsupported"):
        return False
    actual, unsupported = _request_form_pairs(raw, content_type)
    if actual is None or unsupported:
        return False
    actual = list(actual)
    submitter = approved.get("submitter")
    if submitter:
        if submitter in actual:
            actual.remove(submitter)
        elif any(name == submitter[0] for name, _ in actual):
            return False  # the activated submit control's value changed
    return sorted(actual) == sorted(list(approved.get("pairs") or []))


def _network_body_summary(post_data, content_type="") -> dict:
    """Non-replayable identification of exact body bytes plus a bounded redacted preview.

    The hash is over the exact untruncated bytes. Parsing is content-type driven: JSON only for JSON types,
    form fields only for urlencoded bodies (or a legacy body with no content type). Multipart, binary and
    other bodies never put raw text into prompts or logs.
    """
    raw = bytes(post_data) if isinstance(post_data, (bytes, bytearray, memoryview)) else str(post_data or "").encode("utf-8")
    out = {"length": len(raw), "sha256": _sha256_bytes(raw)}
    if not raw:
        out["preview"] = ""
        return out
    base = _content_type_base(content_type)
    is_json = base == "application/json" or base.endswith("+json")
    is_form = base == "application/x-www-form-urlencoded"
    text = _decode_utf8(raw)
    legacy_form = not base and text is not None and "=" in text and not re.search(r"(?i)multipart/|\r\n--", text)
    if is_json and text is not None:
        try:
            out["encoding"] = "json"
            out["preview"] = _redact_network_json(json.loads(text))
            return out
        except Exception:  # noqa: BLE001 - malformed JSON is still redacted binary-ish data
            pass
    if (is_form or legacy_form) and text is not None:
        fields = []
        for name, value in urllib.parse.parse_qsl(text, keep_blank_values=True):
            if PASSWORD_FIELD_RX.search(name):
                fields.append({"name": "<redacted password-like field>", "value": _redacted_value(value)})
            else:
                fields.append({"name": name, "value": _bounded_network_preview(value)})
        if len(fields) > 50:
            fields = fields[:50] + [{"name": "<truncated>", "value": {"fields": len(fields)}}]
        if fields:
            out["encoding"] = "form"
            out["preview"] = fields
            return out
    out["encoding"] = "raw"
    out["preview"] = {"redacted": True, "content_type": base, "bytes": len(raw)}
    return out


def _select_proposals(target: dict, operation_value) -> list[dict]:
    """Resolve the exact option(s) a Playwright select_option call will choose, as far as the live DOM allows."""
    if operation_value is None:
        return []

    def flatten(value, out):
        if isinstance(value, (list, tuple)):
            for item in value:
                flatten(item, out)
        else:
            out.append(value)

    criteria = []
    if isinstance(operation_value, dict) and any(k in operation_value for k in ("values", "value", "label", "index", "elements")):
        if operation_value.get("values") is not None:
            flatten(operation_value.get("values"), criteria)
        if operation_value.get("elements") is not None:
            flatten(operation_value.get("elements"), criteria)
        for key in ("value", "label", "index"):
            if operation_value.get(key) is not None:
                flatten({key: operation_value.get(key)}, criteria)
    else:
        flatten(operation_value, criteria)
    options = target.get("options") or []
    out = []
    for criterion in criteria:
        hit = None
        if isinstance(criterion, dict):
            if criterion.get("index") is not None:
                try:
                    wanted = int(criterion.get("index"))
                    hit = next((o for o in options if int(o.get("index", -1)) == wanted), None)
                except (TypeError, ValueError):
                    hit = None
            if hit is None and criterion.get("value") is not None:
                wanted = str(criterion.get("value"))
                hit = next((o for o in options if str(o.get("value") or "") == wanted), None)
            if hit is None and criterion.get("label") is not None:
                wanted = str(criterion.get("label"))
                hit = next((o for o in options if str(o.get("label") or "") == wanted), None)
        else:
            wanted = str(criterion)
            hit = next((o for o in options if str(o.get("value") or "") == wanted), None) \
                or next((o for o in options if str(o.get("label") or "") == wanted), None)
        if hit is not None:
            out.append({"index": hit.get("index"), "value": str(hit.get("value") or ""),
                        "label": str(hit.get("label") or "")})
        else:
            out.append({"requested": str(criterion if not isinstance(criterion, dict) else json.dumps(criterion, sort_keys=True))})
    return out


def _process_action_data(data: dict, operation: str | None = None, operation_value=None) -> dict:
    """Redact secrets and bind the proposed input value into the exact action being approved."""
    target = data.get("target") or {}
    typing = operation in ("fill", "type") and operation_value is not None
    selecting = operation == "select_option" and operation_value is not None
    typing_password = typing and (target.get("type") or "").lower() == "password"

    def target_match(field):
        if field.get("is_target") is True:
            return True
        target_tag = str(target.get("tag") or "").lower()
        target_type = str(target.get("type") or "").lower()
        field_tag = str(field.get("tag") or "").lower()
        field_type = str(field.get("type") or "").lower()
        tag_ok = not target_tag or not field_tag or field_tag == target_tag
        type_ok = not target_type or field_type in {target_type, target_tag}
        if target.get("ordinal", -1) >= 0 and field.get("ordinal") == target.get("ordinal"):
            return tag_ok and type_ok
        if not target.get("name") or field.get("name") != target.get("name"):
            return False
        return tag_ok and type_ok

    all_fields = []
    for form in data.get("forms") or []:
        all_fields.extend(form.get("fields") or [])
    target_fields = data.get("target_form_fields") or []
    all_fields.extend(target_fields)

    unique_fields = []
    seen = set()
    for field in all_fields:
        if isinstance(field, dict) and id(field) not in seen:
            seen.add(id(field))
            unique_fields.append(field)

    existing_values = {}
    for field in unique_fields:
        ftype = str(field.get("type") or "").lower()
        if "password_value" in field:
            existing = str(field.pop("password_value") or "")
        else:
            existing = str(field.get("value") or "")
        existing_values[id(field)] = existing
        if ftype == "password":
            field["value"] = _redacted_value(existing)
        elif ftype == "hidden" or field.get("hidden_type"):
            field["value"] = _redacted_value(existing)

    matched = False
    if typing:
        typed = str(operation_value)
        data["proposed_value"] = _redacted_value(typed) if typing_password else typed
        for field in unique_fields:
            if not target_match(field):
                continue
            matched = True
            existing = existing_values.get(id(field), "")
            entered = typed if operation == "fill" else existing + typed
            field["entered_value"] = (_redacted_value(entered) if typing_password or str(field.get("type") or "").lower() == "password"
                                      else entered)
        if not matched:
            target_fields.append({"index": len(target_fields), "ordinal": target.get("ordinal", -1),
                                  "name": target.get("name") or "", "type": target.get("type") or target.get("tag") or "",
                                  "label": target.get("aria") or target.get("title") or "",
                                  "value": _redacted_value("") if typing_password else "",
                                  "entered_value": data["proposed_value"]})
            data["target_form_fields"] = target_fields
    elif selecting:
        proposals = _select_proposals(target, operation_value)
        data["proposed_value"] = proposals
        for field in unique_fields:
            if target_match(field):
                field["proposed_value"] = proposals
                matched = True
        if not matched:
            target_fields.append({"index": len(target_fields), "ordinal": target.get("ordinal", -1),
                                  "name": target.get("name") or "", "type": "select",
                                  "label": target.get("aria") or target.get("title") or "",
                                  "value": "", "proposed_value": proposals})
            data["target_form_fields"] = target_fields
    return data

def _action_submitting(data: dict, operation: str, key: str | None) -> bool:
    if operation == "click":
        return bool(data.get("click_submits"))
    if operation != "press":
        return False
    k = str(key or "")
    if data.get("click_submits") and k in ("Enter", "NumpadEnter", " ", "Space", "Spacebar"):
        return True
    if k not in ("Enter", "NumpadEnter") or not data.get("form_present"):
        return False
    target = data.get("target") or {}
    tag, typ = target.get("tag"), (target.get("type") or "").lower()
    if tag == "select":
        return True
    return tag == "input" and typ not in {"button", "submit", "image", "reset", "checkbox", "radio", "file"}


def _classify_action(data: dict, operation: str, key: str | None) -> str | None:
    """login/cart_add/cart_update/form_submit, 'commit' for never-approvable commits, or None for a read-only action."""
    texts = [_action_norm(x) for x in data.get("match_texts") or [] if str(x or "").strip()]
    endpoints = " ".join(str(x or "") for x in (data.get("form_action"), (data.get("control") or {}).get("href")))
    if any(COMMIT_ACTION_RX.search(t) or t in COMMIT_EXACT_LABELS for t in texts) or HARD_WRITE_URL_RX.search(endpoints):
        return "commit"
    target = data.get("target") or {}
    target_type = str(data.get("target_type") or "").lower()
    target_tag = str(target.get("tag") or "").lower()
    password_fill = operation in ("fill", "type") and target_type == "password"
    submitting = _action_submitting(data, operation, key)
    loginish = any(LOGIN_LABEL_RX.search(t) for t in texts)
    if password_fill or (submitting and (data.get("form_has_password") or _login_url(data.get("url")) or loginish)):
        return "login"
    if any(CART_ADD_RX.search(t) for t in texts) or CART_ADD_URL_RX.search(endpoints):
        return "cart_add"
    if any(CART_UPDATE_RX.search(t) for t in texts) or CART_UPDATE_URL_RX.search(endpoints):
        return "cart_update"
    method = str(data.get("form_method") or "get").lower()
    onchange_submits = bool(re.search(r"(?i)\b(?:this\.)?form\.(?:submit|requestSubmit)\s*\(|(?<!\w)(?:submit|requestSubmit)\s*\(\s*\)",
                                      str(target.get("onchange") or "")))
    if operation == "select_option" and target_tag == "select" and (method != "get" or onchange_submits):
        return "form_submit"
    if operation in ("fill", "type"):
        namebits = " ".join(str(target.get(k) or "") for k in ("name", "id", "aria", "title"))
        quantityish = bool(re.search(r"(?i)(?<![a-z])(?:qty|quantity)(?![a-z])", namebits))
        if quantityish and method != "get" and (data.get("form_present") or any(CART_CONTEXT_RX.search(t) for t in texts)):
            return "cart_update"
        if onchange_submits and method != "get":
            return "form_submit"
    if submitting and method != "get" and any(CART_CONTEXT_RX.search(t) for t in texts):
        return "cart_update"
    if submitting and method != "get":
        return "form_submit"
    return None

def _target_selector_summary(data: dict, selector: str | None) -> str:
    d = data.get("control") or data.get("target") or {}
    parts = [str(d.get("tag") or "element")]
    if d.get("id"):
        parts.append("#" + str(d["id"]))
    classes = str(d.get("class") or "").split()
    if classes:
        parts.append("." + ".".join(classes[:4]))
    if d.get("name"):
        parts.append(f"[name={d['name']}]")
    if d.get("type"):
        parts.append(f"[type={d['type']}]")
    if d.get("href"):
        parts.append(f"[href={str(d['href'])[:100]}]")
    if d.get("ordinal", -1) >= 0:
        parts.append(f"[ordinal={d['ordinal']}]")
    summary = "".join(parts)
    return f"{selector} -> {summary}" if selector else summary


def _proposal_summary(fields) -> str:
    bits = []
    for field in fields or []:
        if not isinstance(field, dict):
            continue
        proposed = field.get("entered_value", field.get("proposed_value"))
        if proposed in (None, "", []):
            continue
        name = str(field.get("label") or field.get("name") or field.get("type") or "field")[:60]
        if isinstance(proposed, dict) and proposed.get("redacted"):
            shown = f"<redacted len={proposed.get('length')} sha256={str(proposed.get('sha256'))[:12]}>"
        else:
            shown = json.dumps(proposed, ensure_ascii=False)[:140]
        bits.append(f"{name}={shown}")
    return "; ".join(bits[:4])


def _action_request_from_data(data: dict, kind: str, selector: str | None, nonce: str | None = None,
                              operation: str | None = None, key: str | None = None) -> dict:
    target_label = str(data.get("target_label") or data.get("submit_label") or data.get("control_label") or "")
    target_selector = _target_selector_summary(data, selector)
    fields = json.loads(json.dumps(data.get("target_form_fields") or []))
    page_state = {"url": data.get("url"), "title": data.get("title"), "text": data.get("text"),
                  "forms": data.get("forms") or [], "target": data.get("target_identity")}
    page_state_sha = _canonical_sha(page_state)
    submitted = _action_submitting(data, operation or "", key)
    control_href = str((data.get("control") or {}).get("href") or "")
    target_href = control_href or str((data.get("target") or {}).get("href") or "")
    action_payload = {"url": data.get("url"), "page_state_sha": page_state_sha, "action_kind": kind,
                      "target_label": target_label, "target_selector": target_selector,
                      "form_action": data.get("form_action") or "", "form_method": data.get("form_method") or "",
                      "fields": fields, "operation": operation or "", "submitted": submitted,
                      "control_href": control_href, "target_href": target_href}
    action_sha = _canonical_sha(action_payload)
    nonce = nonce or __import__("secrets").token_hex(16)
    summary_bits = [kind.replace("_", " "), repr(target_label or target_selector), "on", str(data.get("title") or data.get("url"))]
    if data.get("form_action"):
        summary_bits.append(f"as {str(data.get('form_method') or 'GET').upper()} {data.get('form_action')}")
    proposed = _proposal_summary(fields)
    if proposed:
        summary_bits.append("with " + proposed)
    return {"nonce": nonce, "action_kind": kind, "url": str(data.get("url") or ""), "title": str(data.get("title") or ""),
            "target_label": target_label, "target_selector": target_selector, "form_action": data.get("form_action") or "",
            "form_method": data.get("form_method") or "", "fields": fields, "page_state_sha": page_state_sha,
            "action_sha": action_sha, "operation": operation or "", "submitted": submitted,
            "control_href": control_href, "target_href": target_href, "summary": " ".join(summary_bits)[:500]}


def _inspect_action(target, selector: str | None, operation: str, key: str | None) -> dict | None:
    data = target.evaluate(ACTION_INSPECT_JS, {"selector": selector or ""})
    if not isinstance(data, dict):
        return None
    # Raw values stay in memory only, for the exact form-body capability comparison. The request/log copy is redacted.
    raw_form_fields = json.loads(json.dumps(data.get("target_form_fields") or []))
    raw_submitter = json.loads(json.dumps(data.get("submitter") or {}))
    data = _process_action_data(data, operation, key)
    # Select options are resolved against the live DOM before the action; keep the in-memory raw capability in the
    # same post-action state while never copying redacted password placeholders back into it.
    for raw, processed in zip(raw_form_fields, data.get("target_form_fields") or []):
        if str(processed.get("tag") or "").lower() == "select":
            raw["selected_options"] = json.loads(json.dumps(processed.get("selected_options") or []))
            if "selected_values" in processed:
                raw["selected_values"] = list(processed.get("selected_values") or [])
            if "proposed_value" in processed:
                raw["proposed_value"] = json.loads(json.dumps(processed.get("proposed_value") or []))
    kind = _classify_action(data, operation, key)
    if kind is None:
        return None
    if kind == "commit":
        return {"hard": True, "label": data.get("target_label") or data.get("control_label") or data.get("submit_label") or "",
                "url": data.get("url"), "data": data}
    return {"hard": False, "kind": kind, "data": data, "raw_form_fields": raw_form_fields, "raw_submitter": raw_submitter,
            "request": _action_request_from_data(data, kind, selector, operation=operation, key=key)}

def _approval_mismatches(approval, request: dict) -> list[str]:
    if not isinstance(approval, dict) or approval.get("approved") is not True:
        return ["approved"]
    bad = []
    for key in ("nonce", "url", "page_state_sha", "action_kind", "target_label", "action_sha"):
        if approval.get(key) != request.get(key):
            bad.append(key)
    return bad


def _stdio_action_confirm(request: dict):
    """Cold-subprocess confirmation bridge. The harness owns stdin/stdout and replies with {"confirm_reply": ...}."""
    print("ATLAS_CONFIRM_REQUEST " + json.dumps(request), flush=True)
    line = sys.stdin.readline()
    try:
        reply = json.loads(line)
    except Exception:  # noqa: BLE001
        return None
    if isinstance(reply, dict) and "confirm_reply" in reply:
        return reply.get("confirm_reply")
    return reply if isinstance(reply, dict) else None


def _is_third_party_telemetry(url: str, page) -> bool:
    """Known third-party analytics/ad/consent beacons: aborted silently so they never leak data or break read-only pages."""
    if _same_site_write_url(url, page):
        return False
    parts = urllib.parse.urlsplit(str(url or ""))
    host = (parts.hostname or "").lower()
    path = parts.path or "/"
    if not host:
        return False
    if THIRD_PARTY_BEACON_HOST_RX.search(host):
        return True
    return bool((host == "google.com" or host.endswith(".google.com")) and THIRD_PARTY_GOOGLE_BEACON_PATH_RX.search(path))


def _same_site_write_url(url: str, page) -> bool:
    parts = urllib.parse.urlsplit(str(url or ""))
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return False
    host = _host_key(parts.netloc)
    allowed = _allowed_host()
    if allowed and host == _host_key(allowed):
        return True
    current = urllib.parse.urlsplit(str(page.url or "")).netloc
    return bool(current) and host == _host_key(current)


def _strip_action_approval_env(env) -> dict:
    stripped = {}
    for key in list(env):
        if key.startswith("ATLAS_ACTION_APPROVAL"):
            stripped[key] = env.pop(key)
    return stripped


def _restore_action_approval_env(env, stripped: dict) -> None:
    for key in stripped:
        env.pop(key, None)
    env.update(stripped)


def _canonical_host_port(netloc: str) -> str:
    host, port = _host_key(netloc)
    return host + ((":" + port) if port else "")


def _canonical_action_url(url: str, base: str = "") -> str:
    absolute = urllib.parse.urljoin(str(base or ""), str(url or ""))
    parts = urllib.parse.urlsplit(absolute)
    path = parts.path or "/"
    return urllib.parse.urlunsplit((parts.scheme.lower(), _canonical_host_port(parts.netloc), path, parts.query, ""))


def _action_allowance(request: dict, until: float, raw_form_fields=None, raw_submitter=None) -> dict | None:
    """The exact network write capability implied by one approved DOM action.

    There is deliberately no endpoint-family fallback: a JS-only click does not tell Atlas which network write its
    handler will issue, so that write needs its own exact network confirmation. Explicit form/link destinations are
    bound to one canonical URL, one method and (for write-method forms) the approved raw form fields in memory only.
    """
    page_url = str(request.get("url") or "")
    host = _host_key(urllib.parse.urlsplit(page_url).netloc)
    kind = str(request.get("action_kind") or "")
    form_action = str(request.get("form_action") or "")
    method = str(request.get("form_method") or "POST").upper()
    exact = ""
    form_fields = None
    if form_action:
        exact = _canonical_action_url(form_action, page_url)
        host = _host_key(urllib.parse.urlsplit(exact).netloc)
        if method in WRITE_METHODS:
            form_fields = _approved_form_pairs(raw_form_fields, raw_submitter)
            if form_fields.get("unsupported"):
                return None
    else:
        href = str(request.get("control_href") or request.get("target_href") or "")
        if not href.startswith(("http://", "https://")):
            return None
        exact = _canonical_action_url(href, page_url)
        host = _host_key(urllib.parse.urlsplit(exact).netloc)
        method = "GET"  # a link's expected destination is a GET; a POST to it is a different write
    return {"nonce": request.get("nonce"), "until": until, "budget": 1, "action_kind": kind,
            "host": host, "methods": {method}, "exact": exact, "form_fields": form_fields}


def _allowance_matches(allowance: dict, method: str, url: str, body: bytes = b"", content_type: str = "") -> bool:
    if not allowance or int(allowance.get("budget") or 0) <= 0 or time.monotonic() > float(allowance.get("until") or 0):
        return False
    if method.upper() not in set(allowance.get("methods") or ()):
        return False
    parts = urllib.parse.urlsplit(str(url or ""))
    if _host_key(parts.netloc) != allowance.get("host"):
        return False
    if not allowance.get("exact") or _canonical_action_url(url) != allowance.get("exact"):
        return False
    approved_fields = allowance.get("form_fields")
    if approved_fields is not None:
        return _form_body_matches(approved_fields, body, content_type)
    return True


def _network_action_kind(url: str) -> str:
    path = urllib.parse.urlsplit(str(url or "")).path or "/"
    if CART_ADD_URL_RX.search(path):
        return "cart_add"
    if CART_UPDATE_URL_RX.search(path):
        return "cart_update"
    if LOGIN_PATH_RX.search(path):
        return "login"
    return "write"


NETWORK_PAGE_STATE_JS = r"""() => {
  const norm = (x) => (typeof x === 'string' ? x : '').replace(/\s+/g, ' ').trim();
  const vis = (e) => {
    if (!e) return false;
    const r = e.getBoundingClientRect();
    const cs = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none';
  };
  const fieldLabel = (x) => {
    const direct = x.labels && x.labels.length ? norm(x.labels[0].innerText) : '';
    const parent = x.closest && x.closest('label');
    return (direct || (parent && norm(parent.innerText)) || x.getAttribute('aria-label') || x.getAttribute('placeholder') || x.name || '').slice(0, 160);
  };
  const readFields = (f) => [...(f.elements || [])].filter((x) => ['input', 'select', 'textarea'].includes((x.tagName || '').toLowerCase())).map((x, index) => {
    const tag = (x.tagName || '').toLowerCase();
    const type = (x.type || x.tagName || '').toLowerCase();
    const raw = ['checkbox', 'radio'].includes(type) ? (x.checked ? (x.value || 'on') : '') : String(x.value || '');
    const selectedOptions = tag === 'select' ? [...x.options].filter((o) => o.selected).map((o) => ({
      index: [...x.options].indexOf(o), value: o.value || '', label: (o.text || '').trim(), disabled: !!o.disabled})) : [];
    const out = {index, tag, name: x.name || '', type, label: fieldLabel(x), visible: vis(x),
      hidden_type: type === 'hidden', disabled: !!x.disabled, checked: !!x.checked, multiple: !!x.multiple};
    if (tag === 'select') {
      out.selected_options = selectedOptions;
      if (x.multiple) out.selected_values = selectedOptions.map((o) => o.value);
    }
    if (type === 'password') out.password_value = raw;
    else out.value = raw;
    return out;
  });
  const allForms = [...document.querySelectorAll('form')];
  const forms = allForms.map((f, index) => ({
    index, id: f.id || '', name: f.getAttribute('name') || '',
    action: f.getAttribute('action') || f.action || '', method: (f.getAttribute('method') || 'get').toLowerCase(),
    enctype: (f.getAttribute('enctype') || f.enctype || '').toLowerCase(), fields: readFields(f),
  }));
  const bodyText = document.body ? (document.body.innerText || '') : (document.documentElement ? (document.documentElement.innerText || '') : '');
  return {url: location.href, title: document.title || '', text: norm(bodyText).slice(0, 200000), forms,
    epoch: String(window.__atlasPageStateEpoch || '')};
}"""


def _sanitize_network_page_state(data: dict) -> dict:
    """The frame state used for binding, with credential/hidden field values redacted before any hashing or use."""
    clean = json.loads(json.dumps(data or {}))
    for form in clean.get("forms") or []:
        for field in form.get("fields") or []:
            typ = str(field.get("type") or "").lower()
            if "password_value" in field:
                field["value"] = _redacted_value(field.pop("password_value"))
            elif typ == "password" or field.get("hidden_type"):
                field["value"] = _redacted_value(field.get("value"))
    return {"url": str(clean.get("url") or ""), "title": str(clean.get("title") or ""),
            "text": str(clean.get("text") or ""), "forms": clean.get("forms") or [], "target": None,
            "epoch": str(clean.get("epoch") or "")}


REDIRECT_STATUSES = {301, 302, 303, 307, 308}


def _redirected_method(method: str, status: int) -> str:
    method = str(method or "GET").upper()
    if status == 303 or (status in (301, 302) and method == "POST"):
        return "GET"
    return method


def _url_endpoint(url: str) -> str:
    parts = urllib.parse.urlsplit(str(url or ""))
    return (parts.path or "/") + (("?" + parts.query) if parts.query else "")


def _redirect_write_error(dest: str, next_method: str) -> str | None:
    endpoint = _url_endpoint(dest)
    if HARD_WRITE_URL_RX.search(endpoint):
        return ("COMMIT_BLOCKED: checkout, payment, order, booking, deletion and funds-transfer "
                "redirect destinations are never approvable")
    if next_method == "DELETE":
        return "COMMIT_BLOCKED: HTTP DELETE redirect destinations are never approvable"
    path = urllib.parse.urlsplit(dest).path or "/"
    if next_method in WRITE_METHODS or (next_method in ("GET", "HEAD") and MUTATING_GET_URL_RX.search(path)):
        return "ACTION_APPROVAL_REQUIRED: redirect destination is an unapproved mutating request"
    return None


_ACTION_INTERCEPTION_LOCK = __import__("threading").RLock()


def _install_action_interception(page, prepare):
    """Patch Playwright action methods process-wide for one locked run, returning a restore callback."""
    from playwright.sync_api import ElementHandle, Keyboard, Locator, Mouse, Page

    originals = []

    def patch(cls, name, wrapper):
        old = getattr(cls, name)
        originals.append((cls, name, old))
        setattr(cls, name, wrapper(old))

    def locator_selector(loc):
        try:
            return str(loc._impl_obj._selector)  # noqa: SLF001 - summary only; Playwright has no public selector getter
        except Exception:  # noqa: BLE001
            return ""

    def active_element():
        handle = page.evaluate_handle("() => document.activeElement")
        return handle.as_element() or handle

    def point_element(x, y):
        handle = page.evaluate_handle("([x, y]) => document.elementFromPoint(x, y)", [x, y])
        return handle.as_element() or handle

    def wants(kwargs):
        return not kwargs.get("trial")

    def action_value(operation, args, kwargs):
        if operation == "select_option":
            out = {"values": args[0] if args else None}
            for name in ("value", "label", "index"):
                if kwargs.get(name) is not None:
                    out[name] = kwargs.get(name)
            handles = kwargs.get("element")
            if handles is not None:
                if not isinstance(handles, (list, tuple)):
                    handles = [handles]
                elements = []
                for handle in handles:
                    try:
                        elements.append({"value": handle.get_attribute("value") or "",
                                         "label": " ".join((handle.inner_text() or "").split())})
                    except Exception:  # noqa: BLE001 - an unreadable handle is still part of the requested action
                        elements.append({"value": "", "label": ""})
                out["elements"] = elements
            return out
        return (args[0] if operation in ("press", "fill", "type") and args
                else kwargs.get("key", kwargs.get("value", kwargs.get("text"))))

    def loc_action(name, operation):
        def wrapper(old):
            def inner(self, *args, **kwargs):
                if not wants(kwargs):
                    return old(self, *args, **kwargs)
                key = action_value(operation, args, kwargs)
                return prepare(lambda: self, locator_selector(self), operation, key, lambda: old(self, *args, **kwargs))
            inner.__name__ = name
            return inner
        return wrapper

    def page_action(name, operation):
        def wrapper(old):
            def inner(self, selector, *args, **kwargs):
                if not wants(kwargs):
                    return old(self, selector, *args, **kwargs)
                key = action_value(operation, args, kwargs)
                return prepare(lambda: self.locator(selector), str(selector), operation, key,
                               lambda: old(self, selector, *args, **kwargs))
            inner.__name__ = name
            return inner
        return wrapper

    def element_action(name, operation):
        def wrapper(old):
            def inner(self, *args, **kwargs):
                if not wants(kwargs):
                    return old(self, *args, **kwargs)
                key = action_value(operation, args, kwargs)
                return prepare(lambda: self, "", operation, key, lambda: old(self, *args, **kwargs))
            inner.__name__ = name
            return inner
        return wrapper

    for cls in (Locator, Page, ElementHandle):
        for name in ("click", "dblclick"):
            if hasattr(cls, name):
                patch(cls, name, (loc_action if cls is Locator else page_action if cls is Page else element_action)(name, "click"))
        for name, operation in (("fill", "fill"), ("type", "type"), ("press", "press"), ("select_option", "select_option")):
            if hasattr(cls, name):
                patch(cls, name, (loc_action if cls is Locator else page_action if cls is Page else element_action)(name, operation))
    if hasattr(Locator, "press_sequentially"):
        patch(Locator, "press_sequentially", loc_action("press_sequentially", "type"))

    def keyboard_wrapper(operation):
        def wrapper(old):
            def inner(self, *args, **kwargs):
                key = args[0] if args else kwargs.get("key")
                return prepare(active_element, "", operation, key, lambda: old(self, *args, **kwargs))
            return inner
        return wrapper

    if hasattr(Keyboard, "press"):
        patch(Keyboard, "press", keyboard_wrapper("press"))
    for name in ("type", "insert_text"):
        if hasattr(Keyboard, name):
            patch(Keyboard, name, keyboard_wrapper("type"))

    def mouse_wrapper(old):
        def inner(self, x, y, *args, **kwargs):
            return prepare(lambda: point_element(x, y), f"point({x},{y})", "click", None,
                           lambda: old(self, x, y, *args, **kwargs))
        return inner

    for name in ("click", "dblclick"):
        if hasattr(Mouse, name):
            patch(Mouse, name, mouse_wrapper)

    def restore():
        for cls, name, old in reversed(originals):
            setattr(cls, name, old)

    return restore


def run_in_browser(browser, run, confirm_action=None):
    """One task in a fresh context of an open browser (used by main() and by the warm worker, atlas/worker.py)."""
    env = __import__("os").environ
    out = {"answer": None, "error": None, "final_url": None}
    ss = env.get("ATLAS_STORAGE_STATE")  # signed-in runs: cookies from a temp file
    stripped_approval_env = _strip_action_approval_env(env)
    try:
        ctx = browser.new_context(user_agent=UA, service_workers="block", **({"storage_state": ss} if ss else {}))
    except Exception:
        _restore_action_approval_env(env, stripped_approval_env)
        raise
    try:
        action_state = {"fatal": None, "allowance": None, "used_nonces": set(), "consumed_nonces": set(),
                        "submission_nonces": set(), "approved": [], "dom_blocked": []}
        action_secret = __import__("secrets").token_hex(24)
        sim = [tuple(x.split("=", 1)) for x in env.get("ATLAS_SIMULATE", "").split(";") if "=" in x]

        def _note_action_fatal(error, pending=None):
            if action_state["fatal"] is None:
                action_state["fatal"] = {"error": error, "pending": pending}

        def _safe_abort(route, error_code=None):
            with __import__("contextlib").suppress(Exception):
                return route.abort(error_code) if error_code else route.abort()

        def _safe_fulfill(route, **kwargs):
            try:
                return route.fulfill(**kwargs)
            except Exception:  # noqa: BLE001 - navigation may dispose an in-flight subresource response
                return _safe_abort(route)

        def _fetch_checked(route, request, method: str):
            """Fetch with redirects disabled, validate the hop, then hand the validated response back to Chromium.

            Chromium issues the redirect target as a new routed request, so every hop is checked again before the
            destination server is touched. Fulfilling the original response preserves status, headers and Set-Cookie.
            """
            try:
                resp = route.fetch(max_redirects=0)
            except Exception:  # noqa: BLE001 - a failed verification fetch is the same network failure to the page
                return _safe_abort(route)
            first_response = resp
            check_response = resp
            current_url = str(request.url or "")
            current_method = method
            try:
                status = int(check_response.status or 0)
                location = str((check_response.headers or {}).get("location") or "")
            except Exception:  # noqa: BLE001
                status, location = 0, ""
            hops = 0
            while status in REDIRECT_STATUSES and location:
                dest = urllib.parse.urljoin(current_url, location)
                next_method = _redirected_method(current_method, status)
                error = _redirect_write_error(dest, next_method)
                if error:
                    _note_action_fatal(error)
                    return _safe_abort(route, "blockedbyclient")
                hops += 1
                if hops > 10 or next_method not in ("GET", "HEAD"):
                    _note_action_fatal("ACTION_APPROVAL_REQUIRED: redirect chain could not be verified safely")
                    return _safe_abort(route, "blockedbyclient")
                try:
                    # Chromium does not necessarily re-route redirect hops after a fulfilled 3xx, so validate the
                    # chain ourselves first. Only non-mutating GET/HEAD hops are fetched for validation.
                    check_response = route.fetch(url=dest, method=next_method, max_redirects=0)
                    current_url, current_method = dest, next_method
                    status = int(check_response.status or 0)
                    location = str((check_response.headers or {}).get("location") or "")
                except Exception:  # noqa: BLE001 - if a hop cannot be inspected it cannot be followed
                    _note_action_fatal("ACTION_APPROVAL_REQUIRED: redirect chain could not be verified safely")
                    return _safe_abort(route, "blockedbyclient")
            if first_response is not check_response or int(first_response.status or 0) in REDIRECT_STATUSES:
                return _safe_fulfill(route, response=first_response)
            if method != "GET":
                return _safe_fulfill(route, response=resp)
            if sim and request.resource_type == "document":
                try:
                    body = resp.text()
                    for a, b in sim:
                        body = re.sub(r"(?<=[\s\"'.#-])" + re.escape(a) + r"(?=[\s\"'])", b, body)
                    return _safe_fulfill(route, response=resp, body=body)
                except Exception:  # noqa: BLE001
                    return _safe_abort(route)
            return _safe_fulfill(route, response=resp)

        def _write_guard(route):
            """Fail closed on every mutation and validate every redirect hop before Chromium can follow it."""
            request = route.request
            method = str(request.method or "").upper()
            parts = urllib.parse.urlsplit(request.url)
            path = parts.path or "/"
            endpoint = path + (("?" + parts.query) if parts.query else "")
            if env.get("ATLAS_BLOCK_MEDIA", "1") == "1" and request.resource_type in BLOCK_TYPES:
                return _safe_abort(route)
            if request.resource_type != "document" and _is_third_party_telemetry(request.url, page) \
                    and not (HARD_WRITE_URL_RX.search(endpoint) or CART_ADD_URL_RX.search(path)
                             or CART_UPDATE_URL_RX.search(path) or LOGIN_PATH_RX.search(path)):
                return _safe_abort(route, "blockedbyclient")
            if HARD_WRITE_URL_RX.search(endpoint):
                _note_action_fatal("COMMIT_BLOCKED: checkout, payment, order, booking, deletion and funds-transfer "
                                   "endpoints are never approvable")
                return _safe_abort(route, "blockedbyclient")
            mutating_get = method in ("GET", "HEAD") and bool(MUTATING_GET_URL_RX.search(path))
            mutating_method = method in WRITE_METHODS
            if not (mutating_get or mutating_method):
                return _fetch_checked(route, request, method)
            if method == "DELETE":
                _note_action_fatal("COMMIT_BLOCKED: HTTP DELETE is never approvable")
                return route.abort("blockedbyclient")
            try:
                raw_body = _request_post_data_bytes(request)
                content_type = str((request.headers or {}).get("content-type") or "")
            except Exception:  # noqa: BLE001 - an unreadable write body can never be approved exactly
                _note_action_fatal(f"ACTION_APPROVAL_REQUIRED: could not identify a {method} write request body")
                return route.abort("blockedbyclient")
            allowance = action_state.get("allowance")
            if allowance:
                same_destination = method.upper() in set(allowance.get("methods") or ()) \
                    and _host_key(urllib.parse.urlsplit(request.url).netloc) == allowance.get("host") \
                    and allowance.get("exact") and _canonical_action_url(request.url) == allowance.get("exact")
                if same_destination:
                    if _allowance_matches(allowance, method, request.url, raw_body, content_type):
                        allowance["budget"] = int(allowance.get("budget") or 0) - 1
                        action_state["consumed_nonces"].add(allowance["nonce"])
                        if allowance.get("action_kind") in {"login", "form_submit"}:
                            action_state["submission_nonces"].add(allowance["nonce"])
                        if allowance["budget"] <= 0:
                            action_state["allowance"] = None
                        return _fetch_checked(route, request, method)
                    _note_action_fatal("APPROVAL_STATE_MISMATCH: network write did not match the approved DOM action")
                    return route.abort("blockedbyclient")
            network_request = None
            try:
                state_before = _live_network_page_state(request)
                network_request = _network_action_request(request, state_before)
                approval = _ask_confirmation(network_request)
                approval_bad = _approval_mismatches(approval, network_request) if isinstance(approval, dict) else ["approval"]
                if isinstance(approval, dict) and approval.get("approved") is True \
                        and not approval_bad \
                        and network_request["nonce"] not in action_state["used_nonces"]:
                    state_after = _live_network_page_state(request)
                    if _canonical_sha(state_after) != network_request["page_state_sha"] \
                            or state_after.get("url") != network_request["url"]:
                        _note_action_fatal("APPROVAL_STATE_MISMATCH: initiating page state changed during network approval")
                        return route.abort("blockedbyclient")
                    action_state["used_nonces"].add(network_request["nonce"])
                    action_state["consumed_nonces"].add(network_request["nonce"])
                    action_state["submission_nonces"].add(network_request["nonce"])
                    action_state["approved"].append({
                        "nonce": network_request["nonce"], "action_kind": network_request["action_kind"],
                        "url": network_request["url"], "title": network_request["title"],
                        "target_label": network_request["target_label"], "target_selector": network_request["target_selector"],
                        "form_action": network_request["form_action"], "form_method": network_request["form_method"],
                        "fields": json.loads(json.dumps(network_request["fields"])),
                        "page_state_sha": network_request["page_state_sha"],
                        "action_sha": network_request["action_sha"], "operation": "network",
                        "submitted": True, "control_href": "", "target_href": "",
                        "summary": network_request["summary"]})
                    return _fetch_checked(route, request, method)
                if isinstance(approval, dict) and approval.get("approved") is True and (
                        approval_bad or network_request["nonce"] in action_state["used_nonces"]):
                    why = ",".join(approval_bad) if approval_bad else "approval nonce was already used"
                    _note_action_fatal("APPROVAL_STATE_MISMATCH: " + why, network_request)
                    return route.abort("blockedbyclient")
                _note_action_fatal(f"ACTION_APPROVAL_REQUIRED: unapproved {method} request to {endpoint}",
                                   network_request)
                return route.abort("blockedbyclient")
            except Exception:  # noqa: BLE001 - a route failure on a possible write fails closed
                _note_action_fatal(f"ACTION_APPROVAL_REQUIRED: could not verify a {method} write request")
                return route.abort("blockedbyclient")

        # The guard itself performs bounded fetches for every non-aborted request so redirects cannot bypass it.
        ctx.route("**/*", _write_guard)
        blocked = []
        ctx.expose_function("__atlasCommitBlocked", lambda t: blocked.append(str(t)[:120]))
        ctx.add_init_script(COMMIT_GUARD_JS)
        ctx.expose_function("__atlasActionBlocked", lambda t: action_state["dom_blocked"].append(str(t)[:500]))

        def _note_dom_submission(payload):
            try:
                nonce = str((json.loads(str(payload)) or {}).get("nonce") or "")
            except Exception:  # noqa: BLE001 - malformed page evidence is ignored, never trusted
                return
            if nonce:
                action_state["submission_nonces"].add(nonce)

        ctx.expose_function("__atlasActionSubmitted", _note_dom_submission)
        ctx.add_init_script(ACTION_GUARD_JS.replace("__ATLAS_ACTION_SECRET__", action_secret))
        page = ctx.new_page()
        visit = {"value": 0}  # main-frame navigation count: occurrence budgets are per page visit

        def _nav(frame):
            if frame == page.main_frame:
                visit["value"] += 1

        page.on("framenavigated", _nav)
        evidence_record, evidence_compute, evidence_finish = _make_evidence_runtime(page, visit)
        # Model-written clicks/fills/waits default to Playwright's 30 s; a missing element then holds the whole
        # shot for 30 s before the repair can start. Navigation keeps 30 s (slow sites load, they don't vanish).
        act_ms = int(env.get("ATLAS_ACTION_TIMEOUT_MS", "10000") or 0)
        if act_ms > 0:
            page.set_default_timeout(act_ms)
            page.set_default_navigation_timeout(30000)
        # [method, url, main-frame navigation, sends a slot value]: read-only evidence for HTTP replay (compiled.py)
        reqs = out["requests"] = []
        vals = [str(v).casefold() for k, v in json.loads(env.get("ATLAS_PARAMS") or "{}").items()
                if k != "__atlas_allowed_host" and str(v).strip()]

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
        run_globals = getattr(run, "__globals__", globals())
        missing = object()
        old_record = run_globals.get("record_evidence", missing)
        old_compute = run_globals.get("computed_answer", missing)
        run_globals["record_evidence"] = evidence_record
        run_globals["computed_answer"] = evidence_compute
        def _ask_confirmation(request):
            detached = json.loads(json.dumps(request))
            if confirm_action is not None:
                try:
                    return confirm_action(detached)
                except Exception:  # noqa: BLE001 - a confirmer crash is a rejection, never a bypass
                    return None
            if env.get("ATLAS_CONFIRM_STDIO") == "1":
                return _stdio_action_confirm(detached)
            return None

        def _live_network_page_state(request):
            """The live initiating frame state, not the top-level page's URL/title placeholder."""
            frame = None
            try:
                frame = request.frame
            except Exception:  # noqa: BLE001
                frame = None
            target = frame or page.main_frame
            try:
                data = target.evaluate(NETWORK_PAGE_STATE_JS)
            except Exception as e:  # noqa: BLE001 - a detached frame means the approved state no longer exists
                raise RuntimeError("initiating frame is detached or unreadable") from e
            if not isinstance(data, dict):
                raise RuntimeError("initiating frame state is unreadable")
            return _sanitize_network_page_state(data)

        def _network_action_request(request, page_state=None):
            """An exact ActionRequest for a script-initiated network mutation (goto/fetch/XHR), with no DOM target."""
            method = str(request.method or "GET").upper()
            parts = urllib.parse.urlsplit(request.url)
            endpoint = (parts.path or "/") + (("?" + parts.query) if parts.query else "")
            kind = _network_action_kind(request.url)
            page_state = page_state or _live_network_page_state(request)
            page_url = str(page_state.get("url") or page.url or "")
            title = str(page_state.get("title") or page_url)
            target_label = f"{method} {endpoint}"
            target_selector = f"network:{method} {request.url}"
            raw_body = _request_post_data_bytes(request)
            content_type = str((request.headers or {}).get("content-type") or "")
            body = _network_body_summary(raw_body, content_type)
            fields = [{"name": "method", "type": "network_request", "value": method},
                      {"name": "url", "type": "network_request", "value": str(request.url or "")},
                      {"name": "post_body", "type": "network_body", "value": body}]
            page_state_sha = _canonical_sha(page_state)
            nonce = __import__("secrets").token_hex(16)
            submitted = method in WRITE_METHODS or (method in ("GET", "HEAD") and bool(MUTATING_GET_URL_RX.search(parts.path or "/")))
            action_payload = {"url": page_url, "page_state_sha": page_state_sha, "action_kind": kind,
                              "target_label": target_label, "target_selector": target_selector,
                              "form_action": request.url, "form_method": method, "fields": fields,
                              "operation": "network", "submitted": submitted, "control_href": "", "target_href": "",
                              "network_method": method, "network_url": str(request.url or ""),
                              "body_sha256": body["sha256"], "body_length": body["length"]}
            action_sha = _canonical_sha(action_payload)
            body_note = (f"body sha256={body['sha256']} len={body['length']} "
                         f"preview={json.dumps(body.get('preview'), ensure_ascii=False, sort_keys=True)[:180]}")
            summary = f"{kind.replace('_', ' ')} {target_label!r} from {page_url} as {method} {request.url} with {body_note}"
            return {"nonce": nonce, "action_kind": kind, "url": page_url, "title": title,
                    "target_label": target_label, "target_selector": target_selector,
                    "form_action": request.url, "form_method": method, "fields": fields,
                    "page_state_sha": page_state_sha, "action_sha": action_sha,
                    "operation": "network", "submitted": submitted, "control_href": "", "target_href": "",
                    "summary": summary[:500]}

        def _state_mismatch(request, why):
            error = "APPROVAL_STATE_MISMATCH: " + why
            _note_action_fatal(error)
            raise _ApprovalStateMismatch(error)

        def _prepare_action(target_getter, selector, operation, key, call):
            """Synchronously gate one Playwright action. No confirmation, no original call; no re-match, no click."""
            target = target_getter()
            first = _inspect_action(target, selector, operation, key)
            if first is None:
                return call()
            if first.get("hard"):
                label = first.get("label") or "checkout/payment/order control"
                error = (f"COMMIT_BLOCKED: Atlas never confirms, books, pays, purchases or checks out; the action on "
                         f"{label!r} is never approvable")
                _note_action_fatal(error)
                raise RuntimeError(error)
            request = first["request"]
            approval = _ask_confirmation(request)
            if not isinstance(approval, dict) or approval.get("approved") is not True:
                error = "ACTION_APPROVAL_REQUIRED: " + request["summary"]
                _note_action_fatal(error, request)
                raise _ActionApprovalRequired(request)
            bad = _approval_mismatches(approval, request)
            if bad:
                _state_mismatch(request, "approval binding mismatch: " + ",".join(bad))
            if request["nonce"] in action_state["used_nonces"]:
                _state_mismatch(request, "approval nonce was already used")
            action_state["used_nonces"].add(request["nonce"])  # single-use: consumed before the live re-check
            second = _inspect_action(target, selector, operation, key)
            if not second or second.get("hard") or second.get("kind") != request["action_kind"]:
                _state_mismatch(request, "the live action changed while approval was being decided")
            live = _action_request_from_data(second["data"], request["action_kind"], selector, nonce=request["nonce"],
                                             operation=operation, key=key)
            drifted = [k for k in ("url", "action_kind", "target_label", "page_state_sha", "action_sha")
                       if live.get(k) != request.get(k)]
            if drifted:
                _state_mismatch(request, "live page state changed: " + ",".join(drifted))
            nonce = request["nonce"]
            window_ms = int(env.get("ATLAS_ACTION_WINDOW_MS", str(ACTION_WINDOW_MS)) or ACTION_WINDOW_MS)
            until = time.monotonic() + window_ms / 1000.0
            fill_only = operation in ("fill", "type")
            if fill_only:
                action_state["allowance"] = None  # filling/typing is local input only; it never authorizes a network write
            else:
                action_state["allowance"] = _action_allowance(request, until, second.get("raw_form_fields"),
                                                              second.get("raw_submitter"))
            if not fill_only:  # ACTION_GUARD intercepts submit/click, not fill/type; arming fill would leak into submission
                arm_spec = {"secret": action_secret, "nonce": nonce, "action_sha": request["action_sha"],
                            "action_kind": request["action_kind"], "target_label": request["target_label"],
                            "form_action": request["form_action"]}
                armed_dom = target.evaluate("(el, spec) => window.__atlasActionArm && window.__atlasActionArm(spec, el)", arm_spec)
                if armed_dom is not True:
                    _state_mismatch(request, "could not arm the exact approved DOM target")
            performed = False
            try:
                result = call()
                performed = True
                return result
            finally:
                with __import__("contextlib").suppress(Exception):
                    page.wait_for_timeout(min(window_ms, 500))
                allowance = action_state.get("allowance")
                consumed = nonce in action_state["consumed_nonces"]
                if allowance and allowance.get("nonce") == nonce:
                    action_state["allowance"] = None
                with __import__("contextlib").suppress(Exception):
                    page.evaluate("(spec) => window.__atlasActionClear && window.__atlasActionClear(spec)",
                                  {"secret": action_secret, "nonce": nonce})
                if performed or consumed:
                    action_state["approved"].append({
                        "nonce": nonce, "action_kind": request["action_kind"], "url": request["url"],
                        "title": request["title"], "target_label": request["target_label"],
                        "target_selector": request["target_selector"], "form_action": request["form_action"],
                        "form_method": request["form_method"], "fields": json.loads(json.dumps(request["fields"])),
                        "page_state_sha": request["page_state_sha"], "action_sha": request["action_sha"],
                        "operation": request.get("operation") or "",
                        "submitted": operation not in ("fill", "type") and (nonce in action_state["submission_nonces"]
                                                                             or nonce in action_state["consumed_nonces"]),
                        "control_href": request.get("control_href") or "", "target_href": request.get("target_href") or "",
                        "summary": request["summary"]})

        try:
            with _ACTION_INTERCEPTION_LOCK:
                restore_actions = _install_action_interception(page, _prepare_action)
                try:
                    out["answer"] = run(page)
                finally:
                    restore_actions()
        except _ActionApprovalRequired as e:
            out["error"] = str(e)
            out["pending_approval"] = json.loads(json.dumps(e.request))
        except _ApprovalStateMismatch as e:
            out["error"] = str(e)
        except Exception as e:  # noqa: BLE001
            msg = str(e)[:400]
            if msg.startswith(("ACTION_APPROVAL_REQUIRED", "APPROVAL_STATE_MISMATCH", "COMMIT_BLOCKED")):
                out["error"] = msg
            else:
                out["error"] = f"{type(e).__name__}: {msg}"
        finally:
            if old_record is missing:
                run_globals.pop("record_evidence", None)
            else:
                run_globals["record_evidence"] = old_record
            if old_compute is missing:
                run_globals.pop("computed_answer", None)
            else:
                run_globals["computed_answer"] = old_compute
            dls = _dl_finish()
            if dls:
                out["downloads"] = dls
            evidence, computation = evidence_finish()
            if evidence:
                out["evidence"] = evidence
            if computation:
                out["computation"] = computation
            if action_state["approved"]:
                out["approved_actions"] = json.loads(json.dumps(action_state["approved"]))
            if action_state["fatal"] is not None:
                out["answer"] = None
                out["error"] = action_state["fatal"]["error"]
                if action_state["fatal"].get("pending") is not None:
                    out["pending_approval"] = action_state["fatal"]["pending"]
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
        if action_state["dom_blocked"] and action_state["fatal"] is None and not blocked:
            try:
                first_block = json.loads(action_state["dom_blocked"][0])
            except Exception:  # noqa: BLE001
                first_block = {}
            label = first_block.get("label") or first_block.get("kind") or "write"
            out["answer"] = None
            detail = ""
            if first_block.get("kind") or first_block.get("formAction"):
                detail = (f" (kind={first_block.get('kind')!r}, form_action={first_block.get('formAction')!r}, "
                          f"expected={first_block.get('expectedKind')!r}/{first_block.get('expectedFormAction')!r})")
            out["error"] = ("ACTION_APPROVAL_REQUIRED: an unapproved page-script write action on "
                            f"{label!r} was cancelled before the page saw it" + detail)
        if blocked:
            out["answer"] = None
            out["error"] = (f"COMMIT_BLOCKED: Atlas never confirms, books, pays or checks out; the click on "
                            f"{blocked[0]!r} was cancelled. Stop on the availability / cart / review page.")
    finally:
        ctx.close()
        _restore_action_approval_env(env, stripped_approval_env)
    return out
# --- end helpers ---
