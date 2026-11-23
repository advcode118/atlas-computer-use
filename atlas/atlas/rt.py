# --- Atlas runtime helpers (inlined verbatim into generated scripts; no Atlas import needed) ---
import json
import re
import sys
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
                    best = a; break
            if best:
                break
        if not best:
            for a in links:
                c = norm(a["title"] or a["text"]) + " | " + norm(a["text"])
                if m and m in c:
                    best = a; break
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


# --- Widgets that are not plain inputs (general: datepickers, typeaheads, selects with placeholder options) ---
CHOOSE_JS = r"""([sel, want]) => {
  const s = document.querySelector(sel);
  if (!s || s.tagName !== 'SELECT') return {error: 'not a <select>: ' + sel};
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
    the same text (e.g. a pre-filled '19' in an hours box) is skipped; select_option(label=) can hit it."""
    r = ev(page, CHOOSE_JS, [select_sel, str(label)])
    if r.get("error"):
        raise RuntimeError("CHOOSE: " + r["error"])
    page.locator(select_sel).first.select_option(index=r["index"], timeout=8000)
    return r["text"]


SUGGEST_JS = r"""([sel, text]) => {
  const inp = document.querySelector(sel);
  if (!inp) return [];
  const vis = (e) => { const r = e.getBoundingClientRect(); const cs = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none'; };
  const norm = (x) => (x || '').replace(/\s+/g, ' ').trim().toLowerCase();
  const lid = inp.getAttribute('aria-controls') || inp.getAttribute('aria-owns') || inp.getAttribute('list');
  let roots = lid ? [document.getElementById(lid)].filter(Boolean) : [];
  if (!roots.length) { let p = inp.parentElement; for (let i = 0; i < 3 && p; i++, p = p.parentElement) roots.push(p); }
  roots.push(document);
  for (const root of roots) {
    const items = [...root.querySelectorAll('[role=option], li, a, button, [class*=item], [class*=option], [class*=suggest], [class*=result]')]
      .filter((e) => e !== inp && !e.contains(inp) && vis(e) && norm(e.innerText) && norm(e.innerText).length < 160);
    const leaf = items.filter((e) => !items.some((o) => o !== e && e.contains(o)));
    const t = norm(text);
    const hit = leaf.filter((e) => norm(e.innerText).includes(t));
    if (hit.length) return hit.slice(0, 20).map((e) => norm(e.innerText));
  }
  return [];
}"""

CLICK_SUGGEST_JS = r"""([sel, text, nth]) => {
  const inp = document.querySelector(sel);
  const vis = (e) => { const r = e.getBoundingClientRect(); const cs = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none'; };
  const norm = (x) => (x || '').replace(/\s+/g, ' ').trim().toLowerCase();
  const lid = inp.getAttribute('aria-controls') || inp.getAttribute('aria-owns') || inp.getAttribute('list');
  let roots = lid ? [document.getElementById(lid)].filter(Boolean) : [];
  if (!roots.length) { let p = inp.parentElement; for (let i = 0; i < 3 && p; i++, p = p.parentElement) roots.push(p); }
  roots.push(document);
  for (const root of roots) {
    const items = [...root.querySelectorAll('[role=option], li, a, button, [class*=item], [class*=option], [class*=suggest], [class*=result]')]
      .filter((e) => e !== inp && !e.contains(inp) && vis(e) && norm(e.innerText) && norm(e.innerText).length < 160);
    const leaf = items.filter((e) => !items.some((o) => o !== e && e.contains(o)));
    const hit = leaf.filter((e) => norm(e.innerText).includes(norm(text)));
    if (hit.length > nth) { hit[nth].scrollIntoView({block: 'center'}); hit[nth].click(); return norm(hit[nth].innerText); }
  }
  return null;
}"""


def type_and_pick(page, input_sel, text, pick=None, nth=0, wait_ms=6000):
    """Typeahead/autocomplete: type `text`, wait for suggestions, click the nth visible suggestion containing `pick`
    (default: `text`). Returns the clicked suggestion's text. Raises if nothing matching appears."""
    page.click(input_sel, timeout=10000)
    page.fill(input_sel, "", timeout=8000)
    page.locator(input_sel).first.press_sequentially(str(text), delay=60, timeout=15000)
    want = str(pick if pick is not None else text)
    deadline = time.time() + wait_ms / 1000
    while time.time() < deadline:
        if ev(page, SUGGEST_JS, [input_sel, want]):
            break
        page.wait_for_timeout(250)
    got = ev(page, CLICK_SUGGEST_JS, [input_sel, want, int(nth)])
    if not got:
        raise RuntimeError(f"TYPEAHEAD: no suggestion containing {want!r} appeared under {input_sel}")
    page.wait_for_timeout(500)
    return got


MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
          "november", "december"]


def parse_date(text):
    """'2026-12-04', '04/12/2026' (day first), '4 December 2026', 'December 4, 2026', '4 Dec 2026' -> (y, m, d)."""
    s = str(text).strip().lower().replace(",", " ")
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        return int(m.group(1)), int(m.group(2)), int(m.group(3))
    m = re.fullmatch(r"(\d{1,2})[/.](\d{1,2})[/.](\d{4})", s)
    if m:
        return int(m.group(3)), int(m.group(2)), int(m.group(1))
    words = s.split()
    mon = next((i + 1 for w in words for i, name in enumerate(MONTHS) if len(w) >= 3 and name.startswith(w)), None)
    nums = [int(w.rstrip("stndrdth")) for w in words if re.fullmatch(r"\d{1,4}(st|nd|rd|th)?", w)]
    year = next((n for n in nums if n > 31), None)
    day = next((n for n in nums if n <= 31), None)
    if mon and year and day:
        return year, mon, day
    raise RuntimeError(f"DATE: cannot read a date from {text!r}")


CAL_JS = r"""([sel, y, m, d, act]) => {
  const MONTHS = ['january','february','march','april','may','june','july','august','september','october','november','december'];
  const vis = (e) => { const r = e.getBoundingClientRect(); const cs = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none'; };
  const norm = (x) => (x || '').replace(/\s+/g, ' ').trim().toLowerCase();
  const off = (e) => /(^|[\s_-])(disabled|unavailable|blocked|past)([\s_-]|$)/i.test(e.className || '') ||
    e.getAttribute('aria-disabled') === 'true' || e.hasAttribute('disabled');
  const outside = (e) => /(^|[\s_-])(other-month|outside|adjacent|prev-month|next-month|old|new)([\s_-]|$)/i.test(e.className || '');
  // the calendar: the visible element with the most day-number cells (1..31), near the input first
  const inp = document.querySelector(sel);
  const cells = (root) => [...root.querySelectorAll('td, span, button, div, a, [role=gridcell]')]
    .filter((e) => vis(e) && /^\d{1,2}$/.test(norm(e.innerText)) && +norm(e.innerText) >= 1 && +norm(e.innerText) <= 31
      && ![...e.children].some((c) => /^\d{1,2}$/.test(norm(c.innerText))));
  // the smallest visible container that holds one month of day cells
  let cal = null, size = Infinity;
  for (const c of document.querySelectorAll('div, table, tbody, section, [role=dialog], [role=grid]')) {
    if (!vis(c)) continue;
    const n = cells(c).length;
    const k = c.querySelectorAll('*').length;
    if (n >= 28 && n <= 45 && k < size) { cal = c; size = k; }
  }
  if (!cal) return {error: 'no calendar with day cells is visible (open it by clicking the date input first)'};
  // the header text (month + year) is outside the day grid: look in the grid's ancestors
  let box = cal, head = '';
  for (let i = 0; i < 4 && box; i++, box = box.parentElement) {
    const t = norm(box.innerText);
    const mi = MONTHS.findIndex((n) => t.includes(n) || new RegExp('\\b' + n.slice(0, 3) + '\\b').test(t));
    const yi = (t.match(/\b(20\d\d|19\d\d)\b/) || [])[1];
    if (mi >= 0 && yi) { head = {m: mi + 1, y: +yi, box}; break; }
  }
  if (!head) return {error: 'cannot read the calendar month/year'};
  const cur = head.y * 12 + head.m, want = y * 12 + m;
  if (act === 'read') return {y: head.y, m: head.m};
  if (cur !== want) {
    const ctl = [...head.box.querySelectorAll('button, a, span, div, [role=button]')].filter(vis);
    const isNext = (e) => /next|forward|→|›|>|»/i.test((e.getAttribute('aria-label') || '') + ' ' + (e.className || '') + ' ' + norm(e.innerText).slice(0, 3)) && !(e.innerText || '').match(/\d/);
    const isPrev = (e) => /prev|back|←|‹|<|«/i.test((e.getAttribute('aria-label') || '') + ' ' + (e.className || '') + ' ' + norm(e.innerText).slice(0, 3)) && !(e.innerText || '').match(/\d/);
    const b = ctl.filter(want > cur ? isNext : isPrev).filter((e) => !off(e)).sort((a, c) => a.innerText.length - c.innerText.length)[0];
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
    page.click(input_sel, timeout=10000)
    page.wait_for_timeout(400)
    for _ in range(max_months + 1):
        r = ev(page, CAL_JS, [input_sel, y, m, d, "go"])
        if r.get("error"):
            raise RuntimeError("DATEPICKER: " + r["error"])
        if r.get("picked"):
            page.wait_for_timeout(400)
            return page.locator(input_sel).first.input_value(timeout=5000)
        page.wait_for_timeout(300)
    raise RuntimeError("DATEPICKER: month not reached")


# --- Confined file download (GET only, public hosts only, size cap, per-run sandbox dir) ---
_DL_STATE = {"dir": None, "records": []}
DOWNLOAD_MAX_BYTES = 25 * 1024 * 1024
DOWNLOAD_TIMEOUT_S = 30
DOWNLOAD_MAX_REDIRECTS = 5
MAGIC = [(b"%PDF-", "pdf"), (b"PK\x03\x04", "zip"), (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "ole"),
         (b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpg"), (b"GIF8", "gif")]
ZIP_KINDS = {"docx", "xlsx", "pptx", "odt", "ods", "odp", "epub", "zip"}
OLE_KINDS = {"doc", "xls", "ppt", "msg"}


def _public_ip(addr):
    import ipaddress
    ip = ipaddress.ip_address(str(addr).split("%")[0])
    if not ip.is_global or ip.is_multicast:
        raise RuntimeError(f"DOWNLOAD_BLOCKED: non-public address {ip}")


def _public_host(host):
    """Every address the host resolves to must be public (blocks loopback, private, link-local, metadata IPs)."""
    import socket
    if not host:
        raise RuntimeError("DOWNLOAD_BLOCKED: no host")
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError as e:
        raise RuntimeError(f"DOWNLOAD_BLOCKED: {host} does not resolve ({e})")
    for info in infos:
        _public_ip(info[4][0])


def _peer_check(conn_cls):
    """A connection class that re-checks the address it actually connected to (DNS can change after the check)."""
    class Checked(conn_cls):
        def connect(self):
            super().connect()
            try:
                _public_ip(self.sock.getpeername()[0])
            except RuntimeError:
                self.close()
                raise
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
    _public_host(p.hostname)
    return p


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    max_redirections = DOWNLOAD_MAX_REDIRECTS

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_url(newurl)  # every hop must be public http(s) too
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
            return ext if ext in ("csv", "txt", "json", "tsv", "md") else ctype.split("/")[-1]
        except UnicodeDecodeError:
            return "unknown"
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
    loc = page.locator(link).first if isinstance(link, str) else getattr(link, "first", link)
    info = loc.evaluate("e => ({tag: e.tagName.toLowerCase(), href: e.href || ''})", timeout=10000)
    if info.get("tag") not in ("a", "area") or not info.get("href"):
        raise RuntimeError("DOWNLOAD_BLOCKED: download_file needs an <a href> element on the current page")
    url = info["href"]
    _check_url(url)
    cap = min(int(max_bytes or DOWNLOAD_MAX_BYTES), DOWNLOAD_MAX_BYTES)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _SafeRedirect(), _CheckedHTTP(),
                                         _CheckedHTTPS())
    req = urllib.request.Request(url, method="GET", headers={"User-Agent": UA, "Referer": page.url})
    with opener.open(req, timeout=DOWNLOAD_TIMEOUT_S) as resp:
        final_url = resp.geturl()
        _check_url(final_url)
        status = getattr(resp, "status", 200)
        if status != 200:
            raise RuntimeError(f"DOWNLOAD: HTTP {status}")
        clen = resp.headers.get("Content-Length")
        if clen and clen.isdigit() and int(clen) > cap:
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
        with open(dest, "wb") as f:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                size += len(chunk)
                if size > cap:
                    f.close()
                    os.remove(dest)
                    raise RuntimeError(f"DOWNLOAD_BLOCKED: over the {cap}-byte cap")
                if len(head) < 16:
                    head = (head + chunk)[:16]
                h.update(chunk)
                f.write(chunk)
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
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        out = run_in_browser(browser, run)
        browser.close()
    out["run_s"] = round(time.perf_counter() - t0, 2)
    print("ATLAS_RESULT " + json.dumps(out))


def run_in_browser(browser, run):
    """One task in a fresh context of an open browser (used by main() and by the warm worker, atlas/worker.py)."""
    env = __import__("os").environ
    out = {"answer": None, "error": None, "final_url": None}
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
        page = ctx.new_page()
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
        try:
            out["answer"] = run(page)
        except Exception as e:  # noqa: BLE001
            out["error"] = f"{type(e).__name__}: {str(e)[:400]}"
        finally:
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
            ans = str(ans or "").strip() if not isinstance(ans, dict) else ""
            fold = lambda x: " ".join(x.split()).casefold()
            if ans and len(body) >= 200000 and fold(ans) not in fold(out["final_text"]):
                around = page.evaluate(ANSWER_AROUND_JS, ans)
                if around:
                    out["full_text"] = around
            out["final_title"] = page.title()
        except Exception:
            out["final_text"] = ""
    finally:
        ctx.close()
    return out
# --- end helpers ---
