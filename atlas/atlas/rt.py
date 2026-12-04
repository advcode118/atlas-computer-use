# --- Atlas runtime helpers (inlined verbatim into generated scripts; no Atlas import needed) ---
import json
import re
import socket
import sys  # noqa: F401
import time
import urllib.parse
import urllib.request
import uuid
import weakref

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
  const isAttr = (s) => ['text', 'href', 'src', 'value', 'class', 'id'].includes(s) || s.startsWith('data-') || s.startsWith('aria-');
  const normSpec = (name, spec) => {
    if (spec == null) return {name, rel: null, attr: 'text'};
    if (Array.isArray(spec)) {
      if (spec.length === 0) return {name, rel: null, attr: 'text'};
      if (spec.length === 1) return normSpec(name, spec[0]);
      return {name, rel: spec[0] || null, attr: spec[1] || 'text'};
    }
    if (typeof spec === 'object') return {name, rel: spec.rel || null, attr: spec.attr || 'text'};
    const s = String(spec).trim();
    if (!s) return {name, rel: null, attr: 'text'};
    return isAttr(s) ? {name, rel: null, attr: s} : {name, rel: s, attr: 'text'};
  };
  const fs = Array.isArray(fields)
    ? fields.map((f) => ({name: f.name, rel: f.rel || null, attr: f.attr || 'text'}))
    : Object.entries(fields || {}).map(([name, spec]) => normSpec(name, spec));
  return [...document.querySelectorAll(itemSel)].slice(0, limit).map((it) => {
    const o = {};
    for (const f of fs) { const el = f.rel ? it.querySelector(f.rel) : it; o[f.name] = val(el, f.attr); }
    return o;
  });
}"""

RESULT_LIST_JS = r"""([itemSel, fields, resultsSel, limit]) => {
  const val = (el, attr) => !el ? null : attr === 'text' ? (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim()
    : attr === 'href' ? (el.href || el.getAttribute('href')) : attr === 'class' ? el.className : el.getAttribute(attr);
  const isAttr = (s) => ['text', 'href', 'src', 'value', 'class', 'id'].includes(s) || s.startsWith('data-') || s.startsWith('aria-');
  const normSpec = (name, spec) => {
    if (spec == null) return {name, rel: null, attr: 'text'};
    if (Array.isArray(spec)) {
      if (spec.length === 0) return {name, rel: null, attr: 'text'};
      if (spec.length === 1) return normSpec(name, spec[0]);
      return {name, rel: spec[0] || null, attr: spec[1] || 'text'};
    }
    if (typeof spec === 'object') return {name, rel: spec.rel || null, attr: spec.attr || 'text'};
    const s = String(spec).trim();
    if (!s) return {name, rel: null, attr: 'text'};
    return isAttr(s) ? {name, rel: null, attr: s} : {name, rel: s, attr: 'text'};
  };
  const fs = Array.isArray(fields)
    ? fields.map((f) => ({name: f.name, rel: f.rel || null, attr: f.attr || 'text'}))
    : Object.entries(fields || {}).map(([name, spec]) => normSpec(name, spec));
  const landmark = document.querySelector('main, [role=main], #content, article') || document.body;
  if (!landmark) return null;
  let scope = document;
  if (resultsSel) {
    scope = document.querySelector(resultsSel);
    if (!scope) return null;
  }
  return [...scope.querySelectorAll(itemSel)].slice(0, limit).map((it) => {
    const o = {};
    for (const f of fs) { const el = f.rel ? it.querySelector(f.rel) : it; o[f.name] = val(el, f.attr); }
    return o;
  });
}"""

KV_JS = r"""([sel]) => {
  const t = document.querySelector(sel);
  if (!t) return null;
  const out = {};
  const txt = (e) => ((e && (e.innerText || e.textContent)) || '').replace(/\s+/g, ' ').trim();
  const add = (k, v) => {
    const key = txt(k), val = txt(v);
    if (key && val && !(key in out)) out[key] = val;
  };
  if (t.tagName === 'DL') {
    const pushPair = (dt, dd) => {
      if (dt && dd && dt.tagName === 'DT' && dd.tagName === 'DD') add(dt, dd);
    };
    for (const child of t.children) {
      if (child.tagName === 'DT') {
        let dd = child.nextElementSibling;
        while (dd && dd.tagName !== 'DD') dd = dd.nextElementSibling;
        pushPair(child, dd);
      } else {
        pushPair(child.querySelector(':scope > dt'), child.querySelector(':scope > dd'));
      }
    }
    return out;
  }
  for (const tr of t.querySelectorAll('tr')) {
    const cells = [...tr.children].filter((c) => ['TD', 'TH'].includes(c.tagName));
    const th = cells.find((c) => c.tagName === 'TH'), td = cells.find((c) => c.tagName === 'TD');
    if (th && td) add(th, td);
    else if (cells.length === 2 && cells.every((c) => c.tagName === 'TD')) add(cells[0], cells[1]);
  }
  return out;
}"""

LINKS_JS = r"""([sel]) => [...document.querySelectorAll(sel)].map((a) => ({
  href: a.href, text: (a.innerText || a.textContent || '').replace(/\s+/g, ' ').trim(), title: a.getAttribute('title') || '' }))"""


# Script-action recorder. While a model script runs, every public Playwright call it makes outside
# READ_ONLY_CALLS is listed in the run result's `script_calls` (clicks, hovers, typing, evaluate, screenshots,
# request contexts, navigation incl. reloads). The receipt carries them as `script_actions`, so a grader can tell a
# reread that only read from one that reloaded or re-clicked. Harness-owned reads suspend recording per greenlet.
_EFFECT = __import__("threading").local()
READ_ONLY_CALLS = frozenset("""
locator get_by_role get_by_text get_by_label get_by_placeholder get_by_alt_text get_by_title get_by_test_id
frame_locator content_frame owner nth first last filter and_ or_ all count inner_text inner_html text_content
get_attribute input_value is_visible is_hidden is_enabled is_disabled is_checked is_editable bounding_box
all_inner_texts all_text_contents wait_for wait_for_selector wait_for_timeout wait_for_load_state wait_for_url
query_selector query_selector_all title content frames main_frame frame child_frames parent_frame name url
is_detached is_closed viewport_size aria_snapshot cookies storage_state pages
set_default_timeout set_default_navigation_timeout
element_handle element_handles json_value as_element get_property get_properties scroll_into_view_if_needed
""".split())
# Read-only only on these classes (dispose on a Page or BrowserContext would not be).
READ_ONLY_PAIRS = frozenset({"ElementHandle.wait_for_element_state", "ElementHandle.dispose", "JSHandle.dispose",
                             "ElementHandle.owner_frame", "Locator.describe", "Locator.within"})
# Route is not patched: the harness's own request routing calls route.fallback/continue_ during every run; a script
# that installs a route is already recorded through Page.route / BrowserContext.route.
_PATCHED_CLASSES = ("Page", "Frame", "Locator", "FrameLocator", "ElementHandle", "JSHandle", "Keyboard", "Mouse",
                    "Touchscreen", "BrowserContext", "APIRequestContext", "Worker", "Clock", "Tracing")


def _greenlet_key():
    """Playwright's sync API runs event handlers in their own greenlets on the script's thread, interleaved with the
    script whenever either waits on the browser, so suspension is tracked per greenlet, never per thread."""
    try:
        import greenlet
        return id(greenlet.getcurrent())
    except Exception:  # noqa: BLE001
        return 0


class _effect_suspended:
    def __enter__(self):
        susp = _EFFECT.__dict__.setdefault("susp", {})
        self.key = _greenlet_key()
        susp[self.key] = susp.get(self.key, 0) + 1

    def __exit__(self, *exc):
        susp = _EFFECT.__dict__.setdefault("susp", {})
        left = susp.get(self.key, 1) - 1
        if left > 0:
            susp[self.key] = left
        else:
            susp.pop(self.key, None)
        return False


def _note_call(cls_name, name):
    rec = getattr(_EFFECT, "rec", None)
    if rec is None or name in READ_ONLY_CALLS or _EFFECT.__dict__.get("susp", {}).get(_greenlet_key()):
        return
    call = f"{cls_name}.{name}"
    if call in READ_ONLY_PAIRS:
        return
    if call not in rec and len(rec) < 40:
        rec.append(call)


def _capture_after_script_call():
    capture = getattr(_EFFECT, "snapshot_capture", None)
    if capture is None or _EFFECT.__dict__.get("susp", {}).get(_greenlet_key()):
        return
    try:
        capture()
    except Exception:  # noqa: BLE001 - provenance capture must never break the script
        pass


def _install_call_recorder():
    if getattr(_install_call_recorder, "done", False):
        return
    try:
        import functools
        import inspect
        from playwright import sync_api
    except Exception:  # noqa: BLE001
        return
    for cls_name in _PATCHED_CLASSES:
        cls = getattr(sync_api, cls_name, None)
        if cls is None:
            continue
        for name, fn in list(vars(cls).items()):
            if name.startswith("_") or not inspect.isfunction(fn):
                continue

            def wrap(fn=fn, name=name, cls_name=cls_name):
                @functools.wraps(fn)
                def inner(self, *args, **kwargs):
                    _note_call(cls_name, name)
                    result = fn(self, *args, **kwargs)
                    _capture_after_script_call()
                    return result
                return inner
            setattr(cls, name, wrap())
    _install_call_recorder.done = True


def _trusted_read(fn):
    """Harness read helpers run fixed read-only JS: their internal evaluate is not the script acting."""
    import functools

    @functools.wraps(fn)
    def inner(*args, **kwargs):
        with _effect_suspended():
            return fn(*args, **kwargs)
    return inner


def ev(page, js, arg=None):
    """page.evaluate that survives a navigation in flight (SPAs, submit redirects): settle, then retry once."""
    for attempt in range(3):
        try:
            return page.evaluate(js, arg) if arg is not None else page.evaluate(js)
        except Exception as e:  # noqa: BLE001
            if attempt == 2 or not re.search(r"context was destroyed|navigat|Target closed", str(e)):
                raise
            try:
                page.wait_for_load_state("domcontentloaded", timeout=8000)
            except Exception:
                pass
            page.wait_for_timeout(700)


def norm(s):
    return re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).strip()


def _record_goto_response(page, response):
    """Feed goto()'s own main-frame response into the run's bounded navigation diagnostic log."""
    if response is None:
        return
    recorder = getattr(page, "_atlas_record_document_response", None)
    if callable(recorder):
        try:
            recorder(response, True)
        except Exception:  # noqa: BLE001 - diagnostics never break navigation
            pass


def goto(page, url):
    if page.url.startswith("http") and not urllib.parse.urlparse(url).scheme:  # "/hamlet/" relative to the page
        url = urllib.parse.urljoin(page.url, url)

    def capture_snapshot():
        capture = getattr(page, "_atlas_capture_snapshot", None)
        if callable(capture):
            try:
                capture()
            except Exception:  # noqa: BLE001 - evidence capture must never break navigation
                pass

    try:
        response = page.goto(url, wait_until="domcontentloaded", timeout=15000)
        _record_goto_response(page, response)
        capture_snapshot()
        return response
    except Exception as e:  # noqa: BLE001
        # A search box that navigates while typing (autocomplete) can still be loading when the script jumps
        # to a URL: let that navigation settle, then go where the script asked, once.
        if "interrupted by another navigation" not in str(e):
            raise
        try:
            page.wait_for_load_state("domcontentloaded", timeout=8000)
        except Exception:  # noqa: BLE001
            pass
        response = page.goto(url, wait_until="domcontentloaded", timeout=15000)
        _record_goto_response(page, response)
        capture_snapshot()
        return response


@_trusted_read
def expect_page(page, regexes, label, base_host=None):
    """Fail loudly (PAGE_MISMATCH) if navigation landed on a page the map doesn't expect: a staleness signal."""
    path = urllib.parse.urlparse(page.url)
    p = urllib.parse.unquote(path.path) or "/"
    if base_host and path.netloc.lower() != base_host.lower():
        p = "//" + path.netloc.lower() + p
    s = p + (("?" + path.query) if path.query else "")
    if regexes and not any(re.match(rx, s) for rx in regexes):
        raise RuntimeError(f"PAGE_MISMATCH: expected {label}, got {page.url}")


@_trusted_read
def read_field(page, selector, attr="text"):
    v = ev(page, READ_JS, [selector, attr, None])
    if v is None:
        raise RuntimeError(f"SELECTOR_MISSING: {selector}")
    return v


_LIST_ATTR_NAMES = frozenset({"text", "href", "src", "value", "class", "id"})


def _normalize_list_fields(fields):
    """Normalize read_list/read_results_list field specs into [{name, rel, attr}, ...]."""
    if not fields:
        return []
    if isinstance(fields, dict):
        out = []
        for name, spec in fields.items():
            if spec is None:
                rel, attr = None, "text"
            elif isinstance(spec, (list, tuple)):
                if len(spec) == 0:
                    rel, attr = None, "text"
                elif len(spec) == 1:
                    s = "" if spec[0] is None else str(spec[0]).strip()
                    if not s:
                        rel, attr = None, "text"
                    elif s in _LIST_ATTR_NAMES or s.startswith(("data-", "aria-")):
                        rel, attr = None, s
                    else:
                        rel, attr = s, "text"
                else:
                    rel = spec[0] or None
                    attr = spec[1] or "text"
            elif isinstance(spec, dict):
                rel = spec.get("rel") or None
                attr = spec.get("attr") or "text"
            else:
                s = str(spec).strip()
                if not s:
                    rel, attr = None, "text"
                elif s in _LIST_ATTR_NAMES or s.startswith(("data-", "aria-")):
                    rel, attr = None, s
                else:
                    rel, attr = s, "text"
            out.append({"name": str(name), "rel": rel, "attr": str(attr)})
        return out
    out = []
    for f in fields:
        if isinstance(f, dict):
            out.append({"name": str(f["name"]), "rel": f.get("rel") or None, "attr": str(f.get("attr") or "text")})
        else:
            out.append(f)
    return out


@_trusted_read
def read_list(page, item_selector, fields, limit=100):
    items = ev(page, LIST_JS, [item_selector, _normalize_list_fields(fields), limit])
    if not items:
        raise RuntimeError(f"SELECTOR_MISSING: list {item_selector}")
    return items


@_trusted_read
def read_results_list(page, item_selector, fields, results_selector=None, limit=100):
    """Read a results list while distinguishing a trusted empty result set from a missing container."""
    try:
        cap = max(0, min(int(limit or 100), 500))
    except (TypeError, ValueError):
        cap = 100
    items = ev(page, RESULT_LIST_JS, [item_selector, _normalize_list_fields(fields), results_selector, cap])
    if items is None:
        missing = f"results container {results_selector}" if results_selector else "page body/main landmark"
        raise RuntimeError(f"SELECTOR_MISSING: {missing}")
    return items


@_trusted_read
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


def follow(page, link_sel, match, match_by="text", next_sel=None, max_pages=8):
    """Open the link in a link group whose text/title matches; page through `next_sel` if not on this page."""
    max_pages = min(int(max_pages or 1), 8)  # retry/pagination loops stay bounded inside one leaf deadline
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
    _note_call("rt", "http_json")  # a network request
    """No-browser tier: call the JSON endpoint the map found under the page."""
    # Non-browser requests identify themselves honestly (no browser UA); add contact info via ATLAS_CONTACT.
    contact = __import__("os").environ.get("ATLAS_CONTACT", "")
    bot_ua = "atlas-prototype/0.1 (research" + (f"; contact: {contact}" if contact else "") + ")"
    _check_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": bot_ua, "Accept": "application/json"})
    _, strict = _allowed_host_policy()
    handlers = [urllib.request.ProxyHandler({})] if strict else []
    opener = urllib.request.build_opener(*handlers, _SafeRedirect(), _AuditHTTP(), _AuditHTTPS())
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


@_trusted_read
def find_text(page, phrase):
    """Smallest block (table row, list item, definition, paragraph...) containing `phrase`. Returns the best one."""
    hits = ev(page, FIND_JS, [str(phrase), None])
    if not hits:
        raise RuntimeError(f"TEXT_NOT_FOUND: {phrase!r}")
    return hits[0]


@_trusted_read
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
            page.wait_for_load_state("domcontentloaded", timeout=8000)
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
    const isNext = (e) => /next|forward|\u2192|\u203a|>|»/i.test((e.getAttribute('aria-label') || '') + ' ' + (typeof e.className === 'string' ? e.className : '') + ' ' + norm(e.innerText).slice(0, 3)) && !(e.innerText || '').match(/\d/);
    const isPrev = (e) => /prev|back|\u2190|\u2039|<|«/i.test((e.getAttribute('aria-label') || '') + ' ' + (typeof e.className === 'string' ? e.className : '') + ' ' + norm(e.innerText).slice(0, 3)) && !(e.innerText || '').match(/\d/);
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


class _HelperRequestAudit:
    def do_open(self, connection, req, **kwargs):
        audit = getattr(_EFFECT, "request_audit", None)
        row = audit.helper_get(req.full_url) if audit else None
        response = super().do_open(connection, req, **kwargs)
        if row is not None:
            row["disposition"] = "sent"
        return response


class _AuditHTTP(_HelperRequestAudit, urllib.request.HTTPHandler):
    pass


class _AuditHTTPS(_HelperRequestAudit, urllib.request.HTTPSHandler):
    pass


class _CheckedHTTP(_AuditHTTP):
    def http_open(self, req):
        import http.client
        return self.do_open(_peer_check(http.client.HTTPConnection), req)


class _CheckedHTTPS(_AuditHTTPS):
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
    entries, strict = _allowed_host_policy()
    if strict:
        if not entries or not _strict_url_host_allowed(url, entries):
            audit = getattr(_EFFECT, "request_audit", None)
            if audit:
                audit.helper_get(url, "local_abort")
            raise RuntimeError("DOWNLOAD_BLOCKED: host is outside the operator allowed host scope")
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
    _note_call("rt", "download_file")  # a network request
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


# Target-identity evidence local to where a scalar answer sits on the final page (scriptgen._answer_context_identity):
# for each deepest visible element holding the answer as a whole-word match, its record (table row, list item or
# dt/dd group), its table column header, and its outline section headings (nearest preceding heading, then each
# preceding heading of a strictly higher level). A value read from another row/column/section carries that row's,
# column's or section's text, never the requested one.
ANSWER_CONTEXT_JS = r"""(arg) => {
  const isOpts = arg !== null && typeof arg === "object" && !Array.isArray(arg);
  const ans = isOpts ? arg.answer : arg;
  const allowProse = isOpts ? arg.allowProse !== false : true;
  const root = document.querySelector("main") || document.body;
  const clean = (s) => (s || "").replace(/\s+/g, " ").trim();
  const want = clean(String(ans == null ? "" : ans));
  if (!root || !want || want.length > 600) return [];
  const esc = want.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const word = /[\p{L}\p{N}_]/u;
  const numeric = /^[+-]?(?:\d+(?:\.\d+)?|\.\d+)$/.test(want);
  const rx = new RegExp((word.test(want[0]) ? "(?<![\\p{L}\\p{N}_])" : "")
    + (numeric ? "(?<![\\d.,])" : "") + esc
    + (word.test(want[want.length - 1]) ? "(?![\\p{L}\\p{N}_])" : "")
    + (numeric ? "(?![.,]\\d)" : ""), "iu");
  const vis = (el) => {
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && cs.visibility !== "hidden" && cs.display !== "none";
  };
  const skip = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE", "SVG"]);
  const hit = new Set();
  for (const el of root.querySelectorAll("*")) {
    if (skip.has(el.tagName.toUpperCase()) || el.closest("script, style, noscript, template")) continue;
    const t = el.textContent || "";
    if (t.length < want.length || t.length > 20000) continue;
    if (rx.test(clean(t))) hit.add(el);
  }
  const deepest = [];
  for (const el of hit) {
    if (Array.from(el.children).some((c) => hit.has(c)) || !vis(el)) continue;
    deepest.push(el);
    if (deepest.length >= 40) break;
  }
  const heads = [];
  for (const h of root.querySelectorAll("h1, h2, h3, h4, h5, h6")) {
    if (h.closest("footer, nav, aside") || !vis(h)) continue;
    const text = clean(h.innerText || h.textContent || "");
    if (text) heads.push([h, Number(h.tagName[1]), text.slice(0, 200)]);
  }
  const sections = (el) => {
    const chain = [];
    let level = 7;
    for (let i = heads.length - 1; i >= 0 && level > 1; i--) {
      const [h, lv, text] = heads[i];
      if (h.contains(el) || !(h.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING)) continue;
      if (lv < level) {
        chain.push(text);
        level = lv;
      }
    }
    return chain;
  };
  const rowOf = (el) => {
    let r = el.closest("tr, li, dt, dd");
    if (!r && allowProse) r = el.closest("p, pre, blockquote");
    if (!r || !root.contains(r) || r.closest("footer, nav, aside")) return "";
    let text = "";
    if (r.tagName === "DT" || r.tagName === "DD") {
      let s = r;
      while (s.tagName === "DD" && s.previousElementSibling && s.previousElementSibling.tagName === "DD") s = s.previousElementSibling;
      while (s.previousElementSibling && s.previousElementSibling.tagName === "DT") s = s.previousElementSibling;
      const parts = [];
      let seenDD = false;
      for (let n = s; n && (n.tagName === "DT" || n.tagName === "DD"); n = n.nextElementSibling) {
        if (n.tagName === "DT" && seenDD) break;
        if (n.tagName === "DD") seenDD = true;
        if (vis(n)) parts.push(clean(n.innerText || n.textContent || ""));
      }
      text = parts.join(" ");
    } else {
      text = clean(r.innerText || r.textContent || "");
    }
    return text.length <= 1000 ? text : "";
  };
  const columnOf = (el) => {
    const cell = el.closest("td, th");
    const table = cell && cell.closest("table");
    const tr = cell && cell.parentElement;
    if (!table || !tr || tr.tagName !== "TR" || table.closest("footer, nav, aside")) return "";
    let idx = 0;
    for (const c of tr.cells) {
      if (c === cell) break;
      idx += c.colSpan || 1;
    }
    let head = null;
    if (table.tHead && table.tHead.rows.length) head = table.tHead.rows[table.tHead.rows.length - 1];
    else {
      const first = table.rows[0];
      if (first && Array.from(first.cells).every((c) => c.tagName === "TH")) head = first;
    }
    if (!head || head === tr) return "";
    let j = 0;
    for (const c of head.cells) {
      const span = c.colSpan || 1;
      if (idx >= j && idx < j + span) return clean(c.innerText || c.textContent || "").slice(0, 200);
      j += span;
    }
    return "";
  };
  const out = [];
  const seen = new Set();
  for (const el of deepest) {
    const ctx = {row: rowOf(el), column: columnOf(el), sections: sections(el)};
    const key = JSON.stringify(ctx);
    if (!seen.has(key)) {
      seen.add(key);
      out.push(ctx);
    }
  }
  return out;
}"""


PAGE_TEXT_JS = r"""() => {
  const root = document.querySelector("main") || document.body;
  const clean = (s) => (s || "").replace(/\s+/g, " ").trim();
  const vis = (el) => {
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && cs.visibility !== "hidden" && cs.display !== "none" && cs.contentVisibility !== "hidden";
  };
  const cvAuto = [];
  for (const el of document.querySelectorAll("*")) {
    if (getComputedStyle(el).contentVisibility === "auto") {
      cvAuto.push([el, el.hasAttribute("style"), el.getAttribute("style")]);
      el.style.setProperty("content-visibility", "visible", "important");
    }
  }
  let raw = "", all = "", headings = [], primaryHeading = "";
  try {
    raw = root ? (root.innerText || "") : "";
    all = document.body ? (document.body.innerText || "") : "";
    const headingNodes = Array.from(document.querySelectorAll("h1, h2, h3, h4, h5, h6")).filter(vis);
    headings = headingNodes
      .slice(0, 400)
      .map((node) => clean(node.innerText || "").slice(0, 160))
      .filter(Boolean);
    // The single PRIMARY heading: the only distinct heading at the top level present (one h1, or no h1 and one
    // h2, ...). Sibling headings at the top level (cards, directory sections) give none.
    const levelled = headingNodes
      .map((node) => [Number(node.tagName.slice(1)), clean(node.innerText || "").slice(0, 160)])
      .filter((x) => x[1]);
    if (levelled.length) {
      const top = Math.min(...levelled.map((x) => x[0]));
      const tops = Array.from(new Set(levelled.filter((x) => x[0] === top).map((x) => x[1])));
      if (tops.length === 1) primaryHeading = tops[0];
    }
  } finally {
    for (const [el, hadAttr, prevAttr] of cvAuto) {
      if (hadAttr) {
        el.setAttribute("style", prevAttr || "");
      } else {
        el.removeAttribute("style");
      }
    }
  }
  const inputs = [];
  for (const el of (root || document).querySelectorAll("input, textarea, select")) {
    if (inputs.length >= 40) break;
    const type = (el.getAttribute("type") || "").toLowerCase();
    const ac = (el.getAttribute("autocomplete") || "").toLowerCase();
    if (type === "password" || type === "hidden" || ac.includes("password") || !vis(el)) continue;
    const val = el.tagName === "SELECT"
      ? clean((el.options && el.selectedIndex >= 0 && el.options[el.selectedIndex].text) || el.value || "")
      : clean(typeof el.value === "string" ? el.value : "");
    if (!val) continue;
    let label = clean(el.getAttribute("aria-label") || el.getAttribute("placeholder") || el.getAttribute("name") || "");
    if (!label && el.id) {
      const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (lbl) label = clean(lbl.innerText || lbl.textContent || "");
    }
    if (!label) {
      const wrap = el.closest("label");
      if (wrap) label = clean(wrap.innerText || wrap.textContent || "");
    }
    inputs.push([label.slice(0, 80) || el.tagName.toLowerCase(), val.slice(0, 200)]);
  }
  let captureTruncated = false;
  const attributes = [];
  const attributeDetails = [];
  const attrSeen = new Set();
  const attrDetailSeen = new Set();
  for (const el of document.querySelectorAll("[title], [aria-label], [alt], [value], input, textarea, select")) {
    if (attributes.length >= 400 || attributeDetails.length >= 400) { captureTruncated = true; break; }
    const type = (el.getAttribute("type") || "").toLowerCase();
    const ac = (el.getAttribute("autocomplete") || "").toLowerCase();
    if (type === "password" || type === "hidden" || ac.includes("password") || !vis(el)) continue;
    for (const name of ["title", "aria-label", "alt", "value"]) {
      const rawAttr = name === "value" && "value" in el ? el.value : el.getAttribute(name);
      const val = clean(typeof rawAttr === "string" ? rawAttr : "");
      if (!val) continue;
      if (val.length > 500) { captureTruncated = true; continue; }
      if (!attrSeen.has(val)) {
        attrSeen.add(val);
        attributes.push(val);
      }
      const tag = el.tagName.toLowerCase();
      const detailKey = tag + "\u0000" + name + "\u0000" + val;
      if (!attrDetailSeen.has(detailKey)) {
        attrDetailSeen.add(detailKey);
        attributeDetails.push([tag, name, val]);
      }
    }
  }
  const links = [];
  for (const a of document.querySelectorAll("a[href]")) {
    if (links.length >= 300) { captureTruncated = true; break; }
    if (!vis(a)) continue;
    const href = a.href || a.getAttribute("href") || "";
    if (!href) continue;
    if (href.length > 1200) { captureTruncated = true; continue; }
    links.push([clean(a.innerText || a.textContent || "").slice(0, 80), href]);
  }
  const rowTexts = [];
  const rowSel = "tr, li, article, [class*='card'], [class*='result'], [class*='product'], [class*='item'], [class*='row']";
  const sharedClass = (a, b) => Array.from(a.classList || []).some((cls) => (b.classList || []).contains(cls));
  const isRecordElement = (el) => {
    const tag = el.tagName;
    if (tag === "TR" || tag === "LI") return true;
    // A repeated sibling structure is evidence that this element is one record. Merely having a class containing
    // "result" (often the whole results container) is not.
    if (!(el.classList || []).length || !el.parentElement) return false;
    return Array.from(el.parentElement.children).some((sib) => sib !== el && sib.tagName === tag && sharedClass(el, sib));
  };
  for (const el of document.querySelectorAll(rowSel)) {
    if (rowTexts.length >= 300) { captureTruncated = true; break; }
    if (!vis(el) || !isRecordElement(el) || el.closest("footer, nav, aside")) continue;
    // Leaf-most record elements only: a whole results container must not merge distinct rows into one identity unit.
    if (Array.from(el.querySelectorAll(rowSel)).some((child) => isRecordElement(child) && clean(child.innerText || child.textContent || ""))) continue;
    const text = clean(el.innerText || el.textContent || "");
    if (!text || text.length > 1000) continue;
    if (!rowTexts.includes(text)) rowTexts.push(text);
  }
  const dtddGroupText = (r) => {
    let s = r;
    while (s.tagName === "DD" && s.previousElementSibling && s.previousElementSibling.tagName === "DD") s = s.previousElementSibling;
    while (s.previousElementSibling && s.previousElementSibling.tagName === "DT") s = s.previousElementSibling;
    const parts = [];
    let seenDD = false;
    for (let n = s; n && (n.tagName === "DT" || n.tagName === "DD"); n = n.nextElementSibling) {
      if (n.tagName === "DT" && seenDD) break;
      if (n.tagName === "DD") seenDD = true;
      if (vis(n)) parts.push(clean(n.innerText || n.textContent || ""));
    }
    return parts.join(" ");
  };
  const blockTexts = [];
  for (const el of document.querySelectorAll("dt, dd")) {
    if (rowTexts.length >= 300) { captureTruncated = true; break; }
    if (!vis(el) || el.closest("footer, nav, aside")) continue;
    const text = dtddGroupText(el);
    if (text && text.length <= 1000 && !rowTexts.includes(text)) rowTexts.push(text);
  }
  let resultsText = "";
  const scope = document.querySelector("main") || document.body;
  const resultCandSel = "[class*='result'], [id*='result'], [class*='listing'], [id*='listing'], [class*='product-list'], [id*='product-list'], [class*='search-results'], [id*='search-results']";
  const badRegion = /(?:related|recommend|recent|sidebar|secondary|upsell|cross[-_ ]?sell|you may also)/i;
  const candidates = Array.from((scope || document).querySelectorAll(resultCandSel)).filter((el) => vis(el));
  const scored = [];
  for (const el of candidates) {
    if (candidates.some((other) => other !== el && other.contains(el))) continue;
    const label = [el.id || "", typeof el.className === "string" ? el.className : "", el.getAttribute("aria-label") || ""].join(" ");
    let score = /(?:^|[\s_-])(?:search[-_ ]?)?results?(?:[-_ ]?(?:list|container|panel))?(?:[\s_-]|$)/i.test(label) ? 4 : 1;
    if (/(?:listing|product[-_ ]?list)/i.test(label)) score += 2;
    if (badRegion.test(label) || el.closest("aside, [class*='related'], [id*='related'], [class*='sidebar'], [id*='sidebar']")) score -= 10;
    scored.push([score, candidates.indexOf(el), el]);
  }
  scored.sort((a, b) => b[0] - a[0] || a[1] - b[1]);
  if (scored.length && scored[0][0] > 0) {
    const el = scored[0][2];
    resultsText = clean(el.innerText || el.textContent || "").slice(0, 20000);
  }
  return {
    text: raw.slice(0, 200000),
    all_text: all.slice(0, 200000),
    text_length: raw.length,
    all_text_length: all.length,
    title: document.title || "",
    headings,
    primary_heading: primaryHeading,
    inputs,
    attributes,
    attribute_details: attributeDetails,
    links,
    row_texts: rowTexts,
    block_texts: blockTexts,
    results_text: resultsText,
    capture_truncated: captureTruncated
  };
}"""

PAGE_SNAPSHOT_TEXT_CHARS = 50000
PAGE_SNAPSHOT_TOTAL_CHARS = 2000000


MUTATION_STATE_JS = r"""() => {
  const root = document.querySelector("main") || document.body;
  const clean = (s) => (s || "").replace(/\s+/g, " ").trim();
  const vis = (el) => {
    const cs = getComputedStyle(el);
    if (cs.display === "none" || cs.visibility === "hidden") return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const text = clean(root ? (root.innerText || root.textContent || "") : "").slice(0, 20000);
  const sel = "button, input, select, textarea, [role=button], [role=switch], [role=tab], [role=checkbox], [role=radio]";
  const controls = Array.from(document.querySelectorAll(sel))
    .filter((el) => (el.getAttribute("type") || "").toLowerCase() !== "hidden" && vis(el))
    .slice(0, 300)
    .map((el, index) => [
      index,
      el.tagName.toLowerCase(),
      el.getAttribute("type") || "",
      clean(el.innerText || el.textContent || "").slice(0, 120),
      el.getAttribute("aria-label") || "",
      el.getAttribute("aria-expanded") || "",
      el.getAttribute("aria-pressed") || "",
      el.getAttribute("aria-checked") || "",
      el.getAttribute("aria-selected") || "",
      !!el.disabled,
      !!el.checked,
      typeof el.value === "string" ? el.value.slice(0, 200) : ""
    ]);
  return {text, controls};
}"""


BLOCK_TYPES = {"image", "media", "font"}  # never needed to read a page; CSS stays (innerText depends on it)

EXTERNAL_BLOCK_STATUSES = frozenset({401, 403, 429, 451})
DOCUMENT_RESPONSE_LIMIT = 50
_CHALLENGE_TITLE_RE = re.compile(
    r"^\s*(just a moment|attention required!|security check|verify you are human)\b", re.I)
_CHALLENGE_TITLE_WORD_RE = re.compile(r"\b(?:cloudflare|captcha)\b", re.I)
_CHALLENGE_TECHNICAL_RE = re.compile(
    r"cf-(?:chl|challenge|ray|browser-verification)|challenge-platform|g-recaptcha|grecaptcha|hcaptcha", re.I)


def _status_int(value):
    try:
        status = int(value)
    except (TypeError, ValueError):
        return None
    return status if 100 <= status <= 599 else None


def external_block_from_documents(documents, title="", text="", final_document=None):
    """Deterministic external-block observation from the FINAL browser main-frame document response.

    ``documents`` remains the bounded diagnostic history, but an intermediate 403/503 that the script navigated
    past is not the run's final outcome.  Classification therefore inspects ``final_document`` (falling back to
    the last history row for older callers).  Bot-challenge detection is deliberately narrower: a canonical
    interstitial title, or Cloudflare/CAPTCHA technical markers paired with the document's status/title.
    Arbitrary article prose merely mentioning those words never qualifies.
    """
    rows = [row for row in (documents or []) if isinstance(row, dict)]
    last = final_document if isinstance(final_document, dict) else (rows[-1] if rows else None)
    if last is None:
        return None
    status = _status_int(last.get("status"))
    url = str(last.get("url") or "")
    if status in EXTERNAL_BLOCK_STATUSES:
        return {"source": "browser_main_frame", "kind": "http_status", "status": status, "url": url,
                "reason": f"browser main-frame navigation received HTTP {status}"}
    if status is not None and 500 <= status <= 599:
        return {"source": "browser_main_frame", "kind": "server_error", "status": status, "url": url,
                "reason": f"browser main-frame navigation received HTTP {status}"}
    clean_title = " ".join(str(title or "").split())
    clean_text = " ".join(str(text or "").split())[:20000]
    canonical_title = bool(_CHALLENGE_TITLE_RE.search(clean_title))
    technical_marker = bool(_CHALLENGE_TECHNICAL_RE.search(clean_text))
    captcha_title = bool(_CHALLENGE_TITLE_WORD_RE.search(clean_title))
    if status is not None and ((canonical_title and (technical_marker or status < 500)) or (captcha_title and technical_marker)):
        return {"source": "browser_main_frame", "kind": "bot_challenge", "status": status, "url": url,
                "title": clean_title[:160],
                "reason": "browser main-frame navigation ended on a canonical bot-challenge interstitial"}
    return None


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


def _visible_url_claim(value):
    """Whether a scalar is a URL claim (same visible-text rule as contract.py, kept local for script isolation)."""
    if not isinstance(value, str):
        return False
    text = value.strip()
    if not text or any(ch.isspace() for ch in text):
        return False
    lower = text.lower()
    if lower.startswith(("http://", "https://")) or text.startswith(("//", "/", "./", "../", "?", "#")):
        return True
    path = text.split("?", 1)[0].split("#", 1)[0]
    if re.fullmatch(r"\d{1,4}(?:/\d{1,4}){1,3}", path):
        return False
    if re.search(r"\.(?:html?|php|aspx?|jsp|shtml|pdf)$", path, re.I):
        return True
    return "/" in text and bool(re.search(r"[A-Za-z%]", text))


def _visible_url_tokens(text):
    """Complete whitespace-delimited URL tokens in visible page text, case preserved and in page order."""
    out = []
    for raw in re.split(r"\s+", str(text or "")):
        token = raw.strip("\"'`<>()[]{}").rstrip(".,;:!?").strip("\"'`<>()[]{}")
        if token and _visible_url_claim(token):
            out.append(token)
    return out


def _resolved_url_key(value, page_url):
    """Resolved URL comparison key: scheme/host fold case; path, query and fragment never do."""
    if not isinstance(value, str) or not _visible_url_claim(value):
        return None
    try:
        resolved = urllib.parse.urljoin(str(page_url or ""), value.strip())
        parts = urllib.parse.urlsplit(resolved)
        port = parts.port
    except (ValueError, TypeError):
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    scheme = parts.scheme.lower()
    if port is None:
        port = 443 if scheme == "https" else 80
    path = parts.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/") or "/"
    return scheme, parts.hostname.rstrip(".").lower(), port, path, parts.query, parts.fragment


def _observed_url_token(claim, raw_text, page_url):
    """The URL token exactly as the page displayed it when it is the claimed URL, else None."""
    text = str(claim or "").strip()
    tokens = _visible_url_tokens(raw_text)
    for token in tokens:
        if token == text:
            return token
    claimed = _resolved_url_key(text, page_url)
    if claimed is None:
        return None
    for token in tokens:
        if claimed == _resolved_url_key(token, page_url):
            return token
    return None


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


def _params_env():
    env = __import__("os").environ
    try:
        params = json.loads(env.get("ATLAS_PARAMS") or "{}")
    except Exception:
        return {}
    return params if isinstance(params, dict) else {}


def _strict_host_parts(value):
    """Canonical ``(host, non-default port)`` for an operator exact/wildcard host entry or URL."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    explicit_scheme = "://" in text
    try:
        parsed = urllib.parse.urlparse(text if explicit_scheme else "//" + text)
    except ValueError:
        return None
    scheme = parsed.scheme.lower() if explicit_scheme else ""
    if explicit_scheme and scheme not in ("http", "https"):
        return None
    if "@" in parsed.netloc:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    if port == 0:
        return None
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        return None
    if port is not None and {"http": 80, "https": 443}.get(scheme) == port:
        port = None
    return host, port


def _canonical_strict_host_entry(value):
    wildcard = isinstance(value, str) and value.strip().startswith("*.")
    text = value.strip()[2:] if wildcard else str(value or "").strip()
    if not text or any(ch in text for ch in "/?#@"):
        return None
    parts = _strict_host_parts(text)
    if parts is None:
        return None
    host, port = parts
    if ":" in host:
        host = f"[{host}]"
    return ("*." if wildcard else "") + host + (f":{port}" if port is not None else "")


def _allowed_host_policy():
    """Harness-owned host envelope as ``(entries, strict)``; entries may be empty when explicitly capped."""
    env = __import__("os").environ
    params = _params_env()
    raw = params.get("__atlas_allowed_hosts")
    strict = raw is not None
    if raw is None and "ATLAS_ALLOWED_HOSTS" in env:
        try:
            decoded = json.loads(env.get("ATLAS_ALLOWED_HOSTS") or "null")
        except Exception:
            decoded = None
        raw = decoded if isinstance(decoded, list) else []
        strict = True
    if strict:
        values = raw if isinstance(raw, (list, tuple)) else [raw]
        entries = []
        for value in values:
            canonical = _canonical_strict_host_entry(value) if isinstance(value, str) else None
            if canonical is not None and canonical not in entries:
                entries.append(canonical)
        return tuple(entries), True
    host = str(env.get("ATLAS_ALLOWED_HOST") or "").strip()
    if not host:
        host = str(params.get("__atlas_allowed_host") or "").strip()
    return ((host,) if host else ()), False


def _allowed_host():
    entries, _strict = _allowed_host_policy()
    return entries[0] if entries else ""


def _strict_url_host_allowed(url, entries):
    target = _strict_host_parts(url)
    if target is None:
        return False
    target_host, target_port = target
    for pattern in entries:
        wildcard = pattern.startswith("*.")
        parts = _strict_host_parts(pattern[2:] if wildcard else pattern)
        if parts is None:
            continue
        pattern_host, pattern_port = parts
        if wildcard:
            if target_port == pattern_port and target_host.endswith("." + pattern_host):
                return True
        elif (target_host, target_port) == (pattern_host, pattern_port):
            return True
    return False


def _browser_url_allowed_by_host_policy(url, entries):
    """Whether one browser request may be sent under the strict operator host envelope.

    Only known browser-local schemes can bypass the network host check.
    """
    text = str(url or "")
    if not text:
        return False
    try:
        parts = urllib.parse.urlsplit(text)
    except (TypeError, ValueError):
        return False
    if parts.scheme.lower() not in ("http", "https"):
        return parts.scheme.lower() in ("about", "blob", "data")
    return _strict_url_host_allowed(text, entries)


def _record_host_policy_block(context, url):
    sink = getattr(context, "_atlas_host_blocked_sink", None) if context is not None else None
    if isinstance(sink, list) and len(sink) < 8:
        sink.append(str(url or "")[:500])


_CHROMIUM_NETWORK_ARGS = ["--disable-quic", "--dns-prefetch-disable", "--disable-shared-workers",
                          "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"]

_WORKER_GUARD_JS = """(() => {
  for (const name of ["Worker", "SharedWorker"])
    Object.defineProperty(globalThis, name, {value: undefined, writable: false, configurable: false});
})();"""


def _chromium_direct_rules(entries):
    # Chromium evaluates bypass rules for the actual URL, including redirects that skip
    # Playwright routing. Never interpolate a grant as proxy-rule syntax.
    # Chromium's <-loopback> subtracts the implicit DIRECT exception (net/docs/proxy.md).
    # Keep it first: a later explicit host:port grant can then allow just that loopback endpoint.
    rules = ["<-loopback>"]
    for entry in entries:
        wildcard = entry.startswith("*.")
        parts = _strict_host_parts(entry[2:] if wildcard else entry)
        if parts is None:
            continue
        host, port = parts
        if ":" in host and not wildcard:
            if "%" in host:  # a scope id is not part of an IPv6 address literal for these proxy rules
                continue
            try:
                host = "[" + str(__import__("ipaddress").IPv6Address(host)) + "]"
            except ValueError:
                continue
        elif not re.fullmatch(r"[a-z0-9_-]+(?:\.[a-z0-9_-]+)*", host):
            continue
        for scheme, default in (("http", 80), ("https", 443)):
            if port != default:  # an explicit port grant denotes a *non-default* URL port
                rules.append(f"{scheme}://{'*.' if wildcard else ''}{host}:{port or default}")
    return ",".join(rules)


def _browser_context(browser, entries=None, *, guard_workers=False, **options):
    options["service_workers"] = "block"
    # A bound, non-listening local port refuses connections and cannot be taken by a
    # different proxy during the context lifetime. Only explicitly allowed URLs go DIRECT.
    ctx = deny = None
    try:
        if entries is not None:
            deny = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                deny.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            deny.bind(("127.0.0.1", 0))
            proxy_host, proxy_port = deny.getsockname()[:2]
            options["proxy"] = {"server": "http://" + str(proxy_host) + ":" + str(proxy_port),
                                "bypass": _chromium_direct_rules(entries)}
        ctx = browser.new_context(**options)
        if deny is not None:
            ctx.on("close", lambda *_: deny.close())
            ctx._atlas_transport_hosts = frozenset(entries)
        if entries is not None or guard_workers:
            # Context init scripts run in new pages and child frames before document scripts.
            ctx.add_init_script(_WORKER_GUARD_JS)
            ctx._atlas_worker_guard = True
        return ctx
    except BaseException:
        if deny is not None:
            deny.close()
        if ctx is not None:
            ctx.close()
        raise


def _write_request_outside_task_page(request, active_page) -> bool:
    """Fail closed unless a write is provably issued by the task page's main frame.

    Child frames can have separate CDP targets, while redirect interception is attached to the
    page target.  Treating a child frame as covered would not prove redirect coverage.
    """
    if active_page is None:
        return True
    try:
        frame = getattr(request, "frame", None)
        main_frame = getattr(active_page, "main_frame", None)
    except Exception:  # noqa: BLE001 - Playwright raises when the frame is not yet available
        return True
    return frame is None or main_frame is None or frame is not main_frame


def _set_session_parked(ctx, parked):
    # Chromium worker targets don't inherit Playwright's offline or request interception state.
    # Never accept an existing dedicated worker as parked just because its owning page froze.
    sessions = getattr(ctx, "_atlas_lifecycle_sessions", None)
    if sessions is None:
        sessions = ctx._atlas_lifecycle_sessions = {}

        def new_page(_page):
            if getattr(ctx, "_atlas_idle_offline", False):
                ctx.close()  # a popup arriving after the freeze was never safely parked

        ctx.on("page", new_page)
    if parked:
        ctx.set_offline(True)
    pages = set(ctx.pages)
    for closed in sessions.keys() - pages:
        del sessions[closed]
    for page in pages:
        if page.workers:
            raise RuntimeError("guarded session contains an unexpected dedicated worker")
        if page not in sessions:
            sessions[page] = ctx.new_cdp_session(page)
        sessions[page].send("Page.setWebLifecycleState", {"state": "frozen" if parked else "active"})
    if set(ctx.pages) - pages:
        raise RuntimeError("guarded session opened a page during its lifecycle transition")
    if not parked:
        ctx.set_offline(False)
    ctx._atlas_idle_offline = parked


def _redirect_interceptor(page, blocked, *, documents_only=False):
    session = page.context.new_cdp_session(page)

    def paused(event):
        request_id = event["requestId"]
        fail = True
        try:
            headers = event.get("responseHeaders") or []
            location = next((h["value"] for h in headers if h["name"].lower() == "location"), "")
            source = event["request"]["url"]
            fail = bool(location and event.get("responseStatusCode") in (301, 302, 303, 307, 308)
                        and blocked(urllib.parse.urljoin(source, location), source, event))
        finally:
            if fail:
                session.send("Fetch.failRequest", {"requestId": request_id, "errorReason": "BlockedByClient"})
            else:
                session.send("Fetch.continueRequest", {"requestId": request_id})

    session.on("Fetch.requestPaused", paused)
    pattern = {"urlPattern": "*", "requestStage": "Response"}
    if documents_only:
        pattern["resourceType"] = "Document"
    session.send("Fetch.enable", {"patterns": [pattern]})
    return session


class _BrowserRequestAudit:
    def __init__(self, out, env, form_events):
        self.out, self.env, self.form_events = out, env, form_events
        self.rows = out["requests"] = []
        self.by_request = {}
        self.run_id = uuid.uuid4().hex
        self.slots = _write_slot_values(env)

    def helper_get(self, url, disposition="indeterminate"):
        if len(self.rows) >= 300:
            self.out["requests_truncated"] = True
            return None
        row = {"method": "GET", "url": url, "navigation": False, "disposition": disposition,
               "occurrence_id": f"{self.run_id}:{len(self.rows)}"}
        self.rows.append(row)
        return row

    def observe(self, request, disposition=None):
        try:
            url = request.url
            if not url.startswith(("http://", "https://")):
                return
            row = self.by_request.get(request)
            if row is None:
                if len(self.rows) >= 300:
                    self.out["requests_truncated"] = True
                    return
                method = request.method.upper()
                try:
                    nav = request.is_navigation_request() and request.frame.parent_frame is None
                except Exception:  # a popup navigation can precede its frame
                    nav = False
                row = {"method": method, "url": url, "navigation": nav,
                       "occurrence_id": f"{self.run_id}:{len(self.rows)}", "disposition": "indeterminate"}
                self.by_request[request] = row
                self.rows.append(row)
                if method not in _READ_METHOD_NAMES:
                    payload = urllib.parse.unquote_plus(url + " " + _request_post_text(request)).casefold()
                    row["sends_slot"] = any(v in payload for v in self.slots)
                    kind = _write_request_class(request, self.env, self.form_events)
                    if kind in ("telemetry", "form_navigation"):
                        row["kind"] = kind
            if disposition:
                row["disposition"] = disposition
        except Exception:
            self.out["requests_truncated"] = True

    def response(self, response):
        # A persistent context may finish a previous step's request after the next step started.
        if response.request in self.by_request:
            self.observe(response.request, "sent")


def _abort_route(context, route):
    audit = getattr(context, "_atlas_request_audit", None)
    route.abort()
    if audit:
        audit.observe(route.request, "local_abort")


def _dict_answer_context_values(answer, limit=8):
    """Distinct scalar values of a dict answer that ANSWER_CONTEXT_JS can locate, bounded for capture cost/size."""
    if not isinstance(answer, dict):
        return []
    out, seen = [], set()
    for key, value in answer.items():
        if not isinstance(value, (str, int, float)) or isinstance(value, bool):
            continue
        text = str(value).strip()
        if not text or len(text) > 600:
            continue
        marker = " ".join(text.split()).casefold()
        if marker in seen:
            continue
        seen.add(marker)
        out.append((str(key), text))
        if len(out) >= limit:
            break
    return out


def _external_write_allowance(env):
    try:
        params = json.loads(env.get("ATLAS_PARAMS") or "{}")
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(params, dict) or "__max_external_operations" not in params:
        return None
    try:
        value = int(params.get("__max_external_operations"))
    except (TypeError, ValueError):
        return 0  # malformed allowance fails closed
    return max(0, value)


def _url_on_allowed_host(url):
    p = urllib.parse.urlsplit(str(url or ""))
    if p.scheme not in ("http", "https") or not p.netloc:
        return False
    entries, strict = _allowed_host_policy()
    if strict:
        return bool(entries) and _strict_url_host_allowed(str(url or ""), entries)
    allowed = entries[0] if entries else ""
    return bool(allowed) and _host_key(p.netloc) == _host_key(allowed)


_TELEMETRY_WRITE_RX = re.compile(
    r"(?i)(?:^|[/?&._=-])(?:collect|analytics?|beacon|telemetry|track(?:ing)?|pixel|metrics?|consent(?:[-_]?manager)?)"
    r"(?:[/?&._=-]|$)")
_SESSION_OPERATION_RX = re.compile(
    r"(?i)(?:^|[/?&._=-])(?:add[-_]?to[-_]?)?(?:cart|basket|wishlist|favou?rites?|preferences?|filters?|sorting|compare|selection)"
    r"(?:[/?&._=-]|$)")
_COMMIT_WRITE_RX = re.compile(
    r"(?i)(?:^|[/?&._=-])(?:checkout|check[-_]?out|orders?|purchase|payments?|pay|booking|bookings?|confirm|confirmation|reserve|reservation)"
    r"(?:[/?&._=-]|$)")
# Path words that are commit vocabulary only on their own: travel/booking sites routinely POST a read-only
# availability SEARCH to e.g. /reserve.php. A positively identified benign search form may navigate there.
_STRONG_COMMIT_WRITE_RX = re.compile(
    r"(?i)(?:^|[/?&._=-])(?:checkout|check[-_]?out|orders?|purchase|payments?|pay|confirm|confirmation)"
    r"(?:[/?&._=-]|$)")
_SEARCH_SUBMIT_RX = re.compile(
    r"(?i)^\s*(?:find|search|show|filter|look[-_ ]?up|browse|view|list|refine|apply\s+filters?|check\s+availability)\b")
_FORM_COMMIT_RX = re.compile(
    r"(?i)(?:^|[\s/?&._=+:-])(?:purchase|payments?|pay|checkout|check[-_ ]?out|confirm(?:ation)?|"
    r"place[-_ ]?order|delete|send|publish|subscribe|register|sign[-_ ]?in|log(?:in|[-_ ]?in))"
    r"(?=$|[\s/?&._=+:-])")
_READ_METHOD_NAMES = frozenset({"GET", "HEAD", "OPTIONS"})
_ANALYTICS_PAYLOAD_MAX_CHARS = 2048
_FORM_NAV_EVENT_MAX_AGE_S = 15.0


def _request_post_text(request):
    try:
        return str(getattr(request, "post_data", None) or "")
    except Exception:  # noqa: BLE001 - unknown binary/undocumented body: fail closed below
        return "\0"


def _write_slot_values(env):
    try:
        params = json.loads(env.get("ATLAS_PARAMS") or "{}")
    except Exception:  # noqa: BLE001
        return []
    if not isinstance(params, dict):
        return []
    harness = {"__atlas_allowed_host", "__max_external_operations"}
    return [str(v).casefold() for k, v in params.items()
            if k not in harness and not str(k).startswith("__atlas_") and str(v).strip()]


_ANALYTICS_EVENT_KEYS = frozenset({
    "event", "event_name", "event_type", "eventtype", "events", "analytics_event", "metrics", "measurements",
})
_ANALYTICS_PAYLOAD_FORBIDDEN_RX = re.compile(
    r"(?i)(?:pass(?:word)?|passwd|credential|secret|token|cc(?:ard)?|card(?:number)?|cvv|cvc|expiry|expiration|"
    r"sku|cart|basket|order|checkout|payment|comment|message|email|username|user(?:name)?|quantity|price)")


def _small_analytics_payload(body: str, content_type: str) -> bool:
    """True only for a bounded JSON event payload, never for form fields or application-shaped data."""
    text = str(body or "").strip()
    if not text or len(text) > _ANALYTICS_PAYLOAD_MAX_CHARS:
        return False
    ctype = str(content_type or "").split(";", 1)[0].strip().casefold()
    if ctype.startswith(("multipart/form-data", "application/x-www-form-urlencoded")):
        return False
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return False

    def clean_keys(value) -> bool:
        if isinstance(value, dict):
            for key, child in value.items():
                if _ANALYTICS_PAYLOAD_FORBIDDEN_RX.search(str(key)):
                    return False
                if not clean_keys(child):
                    return False
        elif isinstance(value, list):
            return all(clean_keys(child) for child in value[:30])
        return True

    def event_shaped(row) -> bool:
        if not isinstance(row, dict):
            return False
        keys = {str(k).strip().casefold() for k in row}
        return bool(keys & _ANALYTICS_EVENT_KEYS)

    if isinstance(data, dict):
        shaped = event_shaped(data)
        events = data.get("events")
        if not shaped and isinstance(events, list) and events:
            shaped = all(event_shaped(row) for row in events[:20])
    elif isinstance(data, list):
        shaped = bool(data) and len(data) <= 20 and all(event_shaped(row) for row in data)
    else:
        shaped = False
    return shaped and clean_keys(data)


def _main_frame_document_navigation(request) -> bool:
    try:
        if str(getattr(request, "resource_type", "") or "").casefold() != "document":
            return False
    except Exception:  # noqa: BLE001
        return False
    try:
        navigation = bool(request.is_navigation_request())
    except Exception:  # noqa: BLE001
        navigation = bool(getattr(request, "navigation", False))
    try:
        frame = request.frame
        parent = frame.parent_frame if frame is not None else None
        main = parent is None
    except Exception:  # noqa: BLE001
        main = bool(getattr(request, "main_frame", True))
    return navigation and main


def _form_nav_url_key(url: str) -> str:
    try:
        parts = urllib.parse.urlsplit(str(url or ""))
    except (TypeError, ValueError):
        return ""
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return ""
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path or "/", parts.query, ""))


def _safe_form_navigation(request, env, form_events, require_search_label=False) -> bool:
    """A POST main-frame navigation provably came from a benign search/filter-style form."""
    if str(env.get("ATLAS_EFFECT_CLASS") or "").strip().casefold() != "read_only":
        return False
    if not _main_frame_document_navigation(request):
        return False
    if not isinstance(form_events, (list, tuple)):
        return False
    wanted = _form_nav_url_key(getattr(request, "url", ""))
    if not wanted:
        return False
    now = time.monotonic()
    match = None
    for event in reversed(list(form_events)):
        if not isinstance(event, dict):
            continue
        try:
            age = now - float(event.get("_received_at") or 0.0)
        except (TypeError, ValueError):
            continue
        if age > _FORM_NAV_EVENT_MAX_AGE_S:
            continue
        if _form_nav_url_key(event.get("action")) == wanted:
            match = event
            break
    if match is None or str(match.get("method") or "").upper() != "POST":
        return False
    if any(bool(match.get(flag)) for flag in ("password", "payment", "credential", "file_upload")):
        return False
    target = urllib.parse.urlsplit(wanted)
    actionish = (target.path or "") + (("?" + target.query) if target.query else "")
    label = str(match.get("submit_label") or "")
    if require_search_label and not _SEARCH_SUBMIT_RX.search(" ".join(label.split())):
        return False
    return not _FORM_COMMIT_RX.search(label + " " + actionish)


def _write_request_class(request, env, form_events=None):
    """Classify one same-site non-read request for the approval guard.

    Only provably passive operations are telemetry, only named reversible session endpoints are free on a
    session_write step, and only a positively matched benign form POST navigation is a reversible read.
    Everything else stays an accountable external write, so unknown writes remain fail-closed.
    """
    method = str(getattr(request, "method", "GET") or "GET").upper()
    if method in _READ_METHOD_NAMES:
        return "read"
    url = str(getattr(request, "url", "") or "")
    body = _request_post_text(request)
    sent = urllib.parse.unquote_plus(url + " " + body).casefold()
    carries_slot = any(value in sent for value in _write_slot_values(env))
    try:
        resource_type = str(getattr(request, "resource_type", "") or "").casefold()
    except Exception:  # noqa: BLE001
        resource_type = ""
    target = urllib.parse.urlsplit(url)
    pathish = (target.path or "") + (("?" + target.query) if target.query else "")
    effect = str(env.get("ATLAS_EFFECT_CLASS") or "").strip().casefold()
    if _STRONG_COMMIT_WRITE_RX.search(pathish):
        return "external_commit"  # commit vocabulary always wins over a telemetry-looking suffix
    if _COMMIT_WRITE_RX.search(pathish):
        # reserve/booking paths: only a read_only main-frame POST from a form whose submit control is
        # positively a search ("Find Flights") and that has no password/payment/credential/file field.
        if _safe_form_navigation(request, env, form_events, require_search_label=True):
            return "form_navigation"
        return "external_commit"
    if _safe_form_navigation(request, env, form_events):
        return "form_navigation"
    if effect == "session_write" and _SESSION_OPERATION_RX.search(pathish):
        return "session_operation"
    if carries_slot:
        return "external_write"  # a request carrying task slot values is never passive telemetry
    try:
        content_type = str((getattr(request, "headers", {}) or {}).get("content-type") or "").casefold()
    except Exception:  # noqa: BLE001
        content_type = ""
    beacon_transport = resource_type in {"ping", "beacon"}
    analytics_endpoint = bool(_TELEMETRY_WRITE_RX.search(pathish))
    if beacon_transport or (analytics_endpoint and _small_analytics_payload(body, content_type)):
        return "telemetry"
    return "external_write"

NETWORK_JSON_MAX_RESPONSES = 60
NETWORK_JSON_MAX_BODY_BYTES = 256 * 1024
NETWORK_JSON_MAX_TOTAL_BYTES = 2 * 1024 * 1024
NETWORK_JSON_RESOURCE_TYPES = frozenset({"fetch", "xhr"})


def _json_content_type(content_type):
    base = str(content_type or "").split(";", 1)[0].strip().lower()
    return base in ("application/json", "text/json") or base.endswith("+json")


def _network_json_same_site(url, page_url):
    """Same host[:port] as the allowed site when one is configured, otherwise as the page being read."""
    if _url_on_allowed_host(url):
        return True
    try:
        response = urllib.parse.urlsplit(str(url or ""))
        page = urllib.parse.urlsplit(str(page_url or ""))
    except Exception:  # noqa: BLE001
        return False
    if response.scheme not in ("http", "https") or not response.netloc:
        return False
    if page.scheme not in ("http", "https") or not page.netloc:
        return False
    return _host_key(response.netloc) == _host_key(page.netloc)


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


def network_json(page, url_contains=None, action=None, timeout_ms=10000):
    """Placeholder replaced by run_in_browser with the active run's closure-bound JSON capture lookup."""
    raise RuntimeError("NETWORK_JSON_RUNTIME_INACTIVE")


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
        url_claim = _visible_url_claim(quote)
        observed_url = _observed_url_token(quote, live_text, url) if url_claim else None
        if url_claim:
            if observed_url is None:
                raise ValueError("EVIDENCE_NOT_ON_PAGE")
            quote = observed_url  # store the page's spelling, never the script's differently-cased/resolved spelling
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
    if op not in {"count", "sum", "avg", "min", "max", "argmin", "argmax", "diff", "compare"}:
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
    if op in ("min", "max", "argmin", "argmax"):
        minimizing = op in ("min", "argmin")
        pos = (min if minimizing else max)(range(len(items)),
                                           key=lambda i: (nums[i], i if minimizing else -i))
        item = items[pos]
        raw = _decimal_text(nums[pos])
        if op in ("argmin", "argmax"):
            if item.get("label_verified") is not True:
                raise ValueError("COMPUTATION_LABEL_UNVERIFIED")
            return item["label"], {"label": item["label"], "value": raw}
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
        browser = pw.chromium.launch(headless=True, args=_CHROMIUM_NETWORK_ARGS)
        out = run_in_browser(browser, run)
        browser.close()
    out["run_s"] = round(time.perf_counter() - t0, 2)
    print("ATLAS_RESULT " + json.dumps(out))


# Runtime safety net (every run, incl. 0-call replays): a click on, or a form submit by, a control whose label
# confirms a booking/order/payment or checks out is cancelled before the page sees it, and the run fails.
COMMIT_GUARD_JS = r"""(() => {
  const RX = /(^|[^a-z])(confirm[\s_-]*(and|&)[\s_-]*pay|confirm[\s_-]+(my[\s_-]+)?(booking|reservation|order|purchase|payment)|complete[\s_-]+(my[\s_-]+)?(booking|reservation|order|purchase|payment)|place[\s_-]+(my[\s_-]+)?(order|booking)|pay[\s_-]+now|pay[\s_-]+[£$€]\s?\d|buy[\s_-]+now|(proceed|continue|go)[\s_-]+to[\s_-]+(checkout|check out|payment)|check[\s-]?out(?![\s-]*(date|day|time|from|on|in)\b)|submit[\s_-]+(order|booking|reservation|payment))([^a-z]|$)/i;
  const EXACT = /^\W*(confirm|pay)\W*$/i;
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


FORM_NAV_GUARD_JS = r"""(() => {
  if (window.__atlasFormNavGuardInstalled) return;
  window.__atlasFormNavGuardInstalled = true;
  const clean = (s) => (s || "").replace(/\s+/g, " ").trim();
  const credentialName = /(?:^|[^a-z])(?:user(?:name)?|login|email|pass(?:word)?|passwd|credential|otp|secret|token)(?:[^a-z]|$)/i;
  const paymentName = /(?:card(?:number)?|ccnum|cc-number|cvc|cvv|expiry|expiration|iban|accountnumber)/i;
  const report = (form, explicitSubmitter) => {
    try {
      if (!form || form.tagName !== "FORM") return;
      const method = clean(form.getAttribute("method") || "get").toLowerCase();
      if (method !== "post") return;
      const submitter = explicitSubmitter || form.querySelector("button:not([type=button]):not([type=reset]), input[type=submit], input[type=image]");
      const submitLabel = clean(submitter ? (submitter.innerText || submitter.value || submitter.getAttribute("aria-label") || submitter.getAttribute("name") || "") : "").slice(0, 160);
      let password = false, payment = false, credential = false, fileUpload = false;
      for (const el of form.querySelectorAll("input, textarea, select")) {
        const type = (el.getAttribute("type") || "").toLowerCase();
        const ac = (el.getAttribute("autocomplete") || "").toLowerCase();
        const name = [el.getAttribute("name"), el.id, el.getAttribute("aria-label"), el.getAttribute("placeholder")].filter(Boolean).join(" ");
        if (type === "password" || ac.includes("password")) password = true;
        if (type === "file") fileUpload = true;
        if (ac.startsWith("cc-") || paymentName.test(name)) payment = true;
        if (ac === "username" || ac === "email" || credentialName.test(name)) credential = true;
      }
      const data = {
        action: form.action || location.href,
        method: "POST",
        enctype: form.enctype || "",
        submit_label: submitLabel,
        password, payment, credential, file_upload: fileUpload,
      };
      if (window.__atlasFormNavigation) window.__atlasFormNavigation(JSON.stringify(data));
    } catch (_) {}
  };
  document.addEventListener("submit", (ev) => report(ev.target, ev.submitter), true);
  // form.submit() navigates without firing a submit event; report the same facts before it does.
  try {
    const nativeSubmit = HTMLFormElement.prototype.submit;
    HTMLFormElement.prototype.submit = function () {
      report(this, null);
      return nativeSubmit.apply(this, arguments);
    };
  } catch (_) {}
})();"""


def run_in_browser(browser, run, session_ctx=None, session_page=None, keep_open=False):
    """One task in a fresh context of an open browser (used by main() and by the warm worker, atlas/worker.py)."""
    env = __import__("os").environ
    out = {"answer": None, "error": None, "final_url": None}
    persistent = session_ctx is not None and session_page is not None
    page = session_page if persistent else None
    if persistent and getattr(session_ctx, "_atlas_worker_guard", False) is not True:
        raise RuntimeError("persistent context must install the worker guard before creating any page")
    if (str(env.get("ATLAS_EFFECT_CLASS") or "").strip().casefold() == "external_commit"
            and env.get("ATLAS_COMMIT_APPROVED") != "1"):
        out["error"] = "COMMIT_BLOCKED: external_commit requires explicit approval"
        if persistent and keep_open and not getattr(session_ctx, "_atlas_idle_offline", False):
            _set_session_parked(session_ctx, True)
        out["session_alive"] = bool(persistent and keep_open and page is not None and not page.is_closed())
        return out
    host_entries, host_policy_strict = _allowed_host_policy()
    envelope = host_entries if host_policy_strict else None
    write_allowance = _external_write_allowance(env)
    guarded = host_policy_strict or persistent or write_allowance is not None or bool(env.get("ATLAS_EFFECT_CLASS"))
    if persistent:
        ctx = session_ctx
        if getattr(ctx, "_atlas_transport_hosts", None) != (frozenset(envelope) if envelope is not None else None):
            raise RuntimeError("persistent context host envelope changed; start a new session")
    else:
        ss = env.get("ATLAS_STORAGE_STATE")  # signed-in runs: cookies from a temp file
        ctx = _browser_context(browser, envelope, guard_workers=guarded, user_agent=UA,
                               **({"storage_state": ss} if ss else {}))
    blocked = []
    host_blocked = []
    write_budget = {"count": 0, "over": False, "limit": write_allowance}
    form_nav_events = []
    audit = _BrowserRequestAudit(out, env, form_nav_events)
    nav_listener = network_listener = response_listener = None
    snapshot_listeners = []
    try:
        ctx._atlas_request_audit = audit
        ctx.on("request", audit.observe)
        ctx.on("response", audit.response)
        if guarded:
            if not getattr(ctx, "_atlas_websockets_blocked", False):
                # Socket messages have no HTTP method or accountable per-message write budget.
                ctx.route_web_socket("**/*", lambda ws: ws.close(code=1008, reason="Atlas operator policy"))
                ctx._atlas_websockets_blocked = True
        ctx._atlas_block_media = env.get("ATLAS_BLOCK_MEDIA", "1") == "1"
        if ctx._atlas_block_media and not getattr(ctx, "_atlas_media_route_installed", False):
            media_context_ref = __import__("weakref").ref(ctx)

            def _media(route):
                context = media_context_ref()
                block = getattr(context, "_atlas_block_media", True) if context is not None else True
                if block and route.request.resource_type in BLOCK_TYPES:
                    return _abort_route(context, route)
                return route.fallback()
            ctx.route("**/*", _media)  # on: replay_bench 20 Nov, 74/74 same answers
            ctx._atlas_media_route_installed = True
        sim = [tuple(x.split("=", 1)) for x in env.get("ATLAS_SIMULATE", "").split(";") if "=" in x]
        # route.fetch follows redirects independently of Chromium's native network controls.
        ctx._atlas_simulate = [] if host_policy_strict or persistent or write_allowance is not None else sim
        if sim and not getattr(ctx, "_atlas_simulate_route_installed", False):
            sim_context_ref = __import__("weakref").ref(ctx)

            def _h(route):
                # simulated redesign (demo only): rename class/id tokens in HTML documents
                context = sim_context_ref()
                sim_now = getattr(context, "_atlas_simulate", []) if context is not None else []
                if not sim_now or route.request.resource_type != "document":
                    return route.fallback()
                resp = route.fetch(max_redirects=0)
                body = resp.text()
                for a, b in sim_now:
                    body = re.sub(r"(?<=[\s\"'.#-])" + re.escape(a) + r"(?=[\s\"'])", b, body)
                route.fulfill(response=resp, body=body)
            ctx.route("**/*", _h)
            ctx._atlas_simulate_route_installed = True
        ctx._atlas_host_policy_state = {"active": host_policy_strict, "entries": host_entries}
        ctx._atlas_host_blocked_sink = host_blocked
        if not getattr(ctx, "_atlas_host_policy_route_installed", False):
            host_context_ref = __import__("weakref").ref(ctx)

            def _host_policy(route):
                context = host_context_ref()
                state = getattr(context, "_atlas_host_policy_state", None) if context is not None else None
                if not state or not state.get("active"):
                    return route.fallback()
                url = str(getattr(route.request, "url", "") or "")
                if _browser_url_allowed_by_host_policy(url, tuple(state.get("entries") or ())):
                    return route.fallback()
                _record_host_policy_block(context, url)
                return _abort_route(context, route)
            ctx.route("**/*", _host_policy)
            ctx._atlas_host_policy_route_installed = True
        active_page_cell = {"page": None}
        if write_allowance is not None or persistent:
            if not getattr(ctx, "_atlas_write_budget_route_installed", False):
                write_context_ref = __import__("weakref").ref(ctx)

                def _write_budget(route):
                    context = write_context_ref()
                    sink = getattr(context, "_atlas_write_budget_sink", None) if context is not None else None
                    request = route.request
                    method = str(getattr(request, "method", "") or "").upper()
                    write = method not in ("GET", "HEAD", "OPTIONS")
                    url = str(getattr(request, "url", "") or "")
                    if sink is None and write:
                        return _abort_route(context, route)  # persistent page between steps
                    host_state = getattr(context, "_atlas_host_policy_state", None) if context is not None else None
                    if (host_state and host_state.get("active")
                            and not _browser_url_allowed_by_host_policy(url, tuple(host_state.get("entries") or ()))):
                        _record_host_policy_block(context, url)
                        return _abort_route(context, route)
                    same_site = _url_on_allowed_host(url)
                    # Without an allowed host every non-GET HTTP(S) write is treated conservatively as in scope.
                    if not same_site and not _allowed_host():
                        same_site = urllib.parse.urlsplit(url).scheme in ("http", "https")
                    if write and _write_request_outside_task_page(request, active_page_cell.get("page")):
                        # Ownership is a redirect-coverage precondition, independent of host scope or
                        # whether this particular step installed a numeric write allowance.
                        sink["over"] = True
                        return _abort_route(context, route)
                    if not write or not same_site or sink.get("limit") is None:
                        return route.fallback()
                    guard_env = getattr(context, "_atlas_write_budget_env", env) if context is not None else env
                    write_class = _write_request_class(request, guard_env, form_events=getattr(context, "_atlas_form_nav_sink", None))
                    sink.setdefault("classes", []).append(write_class)
                    if write_class in ("telemetry", "session_operation", "form_navigation"):
                        return route.fallback()  # passive telemetry and reversible session state are not external commits
                    if sink["count"] >= int(sink.get("limit") or 0):
                        sink["over"] = True
                        return _abort_route(context, route)
                    sink["count"] += 1
                    return route.fallback()
                ctx.route("**/*", _write_budget)
                ctx._atlas_write_budget_route_installed = True
            ctx._atlas_write_budget_env = {k: env.get(k) for k in ("ATLAS_PARAMS", "ATLAS_EFFECT_CLASS")}
        try:
            from .contract import url_is_third_party_tracker as _url_is_third_party_tracker  # noqa: PLC0415
        except ImportError:  # generated scripts inline this file as a top-level module
            try:
                from atlas.contract import url_is_third_party_tracker as _url_is_third_party_tracker  # noqa: PLC0415
            except ImportError:
                def _url_is_third_party_tracker(url, page_or_site=None):
                    return False
        tracker_site = _allowed_host() or env.get("ATLAS_START_URL") or ""
        tracker_guard_active = (
            str(env.get("ATLAS_EFFECT_CLASS") or "").strip().casefold() == "read_only"
            and bool(tracker_site)
        )
        if not getattr(ctx, "_atlas_tracker_guard_installed", False):
            tracker_ctx_ref = __import__("weakref").ref(ctx)

            def _block_readonly_third_party_trackers(route):
                context = tracker_ctx_ref()
                state = getattr(context, "_atlas_tracker_guard_state", None) if context is not None else None
                if not state or not state.get("active"):
                    return route.fallback()
                request = route.request
                method = str(getattr(request, "method", "GET") or "GET").upper()
                if method in ("GET", "HEAD", "OPTIONS"):
                    return route.fallback()
                url = str(getattr(request, "url", "") or "")
                if _url_is_third_party_tracker(url, state.get("site")):
                    return _abort_route(context, route)
                return route.fallback()

            ctx.route("**/*", _block_readonly_third_party_trackers)
            ctx._atlas_tracker_guard_installed = True
        ctx._atlas_tracker_guard_state = {"active": tracker_guard_active, "site": tracker_site}
        if not getattr(ctx, "_atlas_form_nav_guard_installed", False):
            form_context_ref = __import__("weakref").ref(ctx)

            def _form_navigation(payload):
                context = form_context_ref()
                sink = getattr(context, "_atlas_form_nav_sink", None) if context is not None else None
                if sink is None:
                    return
                try:
                    event = json.loads(str(payload or ""))
                except (TypeError, ValueError):
                    return
                if isinstance(event, dict):
                    event["_received_at"] = time.monotonic()
                    sink.append(event)
                    del sink[:-20]
            ctx.expose_function("__atlasFormNavigation", _form_navigation)
            ctx.add_init_script(FORM_NAV_GUARD_JS)
            ctx._atlas_form_nav_guard_installed = True
        ctx._atlas_form_nav_sink = form_nav_events
        if env.get("ATLAS_COMMIT_GUARD", "1") == "1":
            if not getattr(ctx, "_atlas_commit_guard_installed", False):
                context_ref = __import__("weakref").ref(ctx)

                def _commit_blocked(t):
                    context = context_ref()
                    sink = getattr(context, "_atlas_blocked_sink", None) if context is not None else None
                    if sink is not None:
                        sink.append(str(t)[:120])
                ctx.expose_function("__atlasCommitBlocked", _commit_blocked)
                ctx.add_init_script(COMMIT_GUARD_JS)
                ctx._atlas_commit_guard_installed = True
            ctx._atlas_blocked_sink = blocked
        redirect_guard_needed = host_policy_strict or persistent or write_allowance is not None
        ctx_ref = weakref.ref(ctx)

        def redirect_blocked(target, source, event):
            context = ctx_ref()
            hosts = getattr(context, "_atlas_transport_hosts", None)
            if hosts is not None and not _browser_url_allowed_by_host_policy(target, hosts):
                _record_host_policy_block(context, target)
                return True
            method = event["request"]["method"].upper()
            # Playwright does not reroute the next hop. Never let a previously authorized
            # write retransmit its body without another write-budget decision.
            return (method not in _READ_METHOD_NAMES and event["responseStatusCode"] != 303
                    and not (method == "POST" and event["responseStatusCode"] in (301, 302)))

        def install_redirect_guard(candidate):
            if redirect_guard_needed and not getattr(candidate, "_atlas_redirects", None):
                candidate._atlas_redirects = _redirect_interceptor(candidate, redirect_blocked)

        def guard_popup(candidate):
            try:
                install_redirect_guard(candidate)
            except Exception:
                ctx.close()  # an unguarded popup cannot remain in a guarded context

        if redirect_guard_needed:
            for existing in list(ctx.pages):
                install_redirect_guard(existing)
            ctx.on("page", guard_popup)
        if page is None:
            page = ctx.new_page()
        active_page_cell["page"] = page
        install_redirect_guard(page)
        visit = {"value": 0}  # main-frame navigation count: occurrence budgets are per page visit
        visited_urls = []
        visited_seen = set()

        def _nav_url(value):
            try:
                url = urllib.parse.urldefrag(str(value or ""))[0]
                parts = urllib.parse.urlsplit(url)
            except Exception:  # noqa: BLE001 - provenance capture must never break the run
                return ""
            return url if parts.scheme in ("http", "https") and parts.netloc else ""

        def _remember_url(value):
            url = _nav_url(value)
            if not url or url in visited_seen or len(visited_urls) >= 50:
                return
            visited_seen.add(url)
            visited_urls.append(url)

        def _finish_visited_urls():
            final = _nav_url(page.url)
            if final and final not in visited_seen:
                if len(visited_urls) >= 50:
                    visited_seen.discard(visited_urls.pop())
                visited_seen.add(final)
                visited_urls.append(final)
            out["visited_urls"] = list(visited_urls)

        _remember_url(page.url)

        def _nav(frame):
            if frame == page.main_frame:
                visit["value"] += 1
                _remember_url(frame.url)

        page.on("framenavigated", _nav)
        nav_listener = _nav

        document_responses = []
        document_response_ids = set()
        document_responses_truncated = {"value": False}
        final_document_response = {"value": None}

        def _record_document_response(response, force_navigation=False):
            """Bounded diagnostic log of main-frame document responses; separate from the request audit."""
            try:
                request = response.request
                navigation = force_navigation
                if not navigation:
                    navigation = (request.resource_type == "document" and request.is_navigation_request()
                                  and request.frame.parent_frame is None)
                if not navigation:
                    return
                key = id(response)
                if key in document_response_ids:
                    return
                document_response_ids.add(key)
                row = {"url": str(response.url or getattr(request, "url", "") or ""),
                       "status": _status_int(getattr(response, "status", None)) or 0}
                final_document_response["value"] = dict(row)  # independent of the bounded diagnostic history
                if len(document_responses) >= DOCUMENT_RESPONSE_LIMIT:
                    document_responses_truncated["value"] = True
                else:
                    document_responses.append(row)
            except Exception:  # noqa: BLE001 - provenance capture must never break the run
                pass

        page.on("response", _record_document_response)
        response_listener = _record_document_response
        try:
            page._atlas_record_document_response = _record_document_response
        except Exception:  # noqa: BLE001
            pass
        evidence_record, evidence_compute, evidence_finish = _make_evidence_runtime(page, visit)
        # Model-written clicks/fills/waits default to Playwright's 30 s; a missing element then holds the whole
        # shot for 30 s before the repair can start. Navigation keeps 30 s (slow sites load, they don't vanish).
        act_ms = int(env.get("ATLAS_ACTION_TIMEOUT_MS", "10000") or 0)
        if act_ms > 0:
            page.set_default_timeout(act_ms)
            page.set_default_navigation_timeout(15000)
        if persistent or write_allowance is not None:
            ctx._atlas_write_budget_sink = write_budget
        if persistent and getattr(ctx, "_atlas_idle_offline", False):
            _set_session_parked(ctx, False)

        network_entries = []
        network_pending = []
        network_seen = {}
        network_state = {"total_bytes": 0, "truncated": False}

        def _network_entry_result(entry):
            if "json" in entry:
                return json.loads(json.dumps(entry["json"]))  # detached: script edits never rewrite capture
            return str(entry.get("text") or "")

        def _capture_network_response(response):
            """Store one bounded same-site fetch/XHR JSON body; never let capture break the script."""
            try:
                request = response.request
                if request.resource_type not in NETWORK_JSON_RESOURCE_TYPES:
                    return None
                if not _json_content_type(response.headers.get("content-type")):
                    return None
                if not _network_json_same_site(response.url, page.url):
                    return None
                if len(network_entries) >= NETWORK_JSON_MAX_RESPONSES:
                    network_state["truncated"] = True
                    return None
                raw = response.body() or b""
                key = (response.url, int(response.status), len(raw), hash(raw))
                if key in network_seen:
                    return network_seen[key]
                truncated = len(raw) > NETWORK_JSON_MAX_BODY_BYTES
                stored = raw[:NETWORK_JSON_MAX_BODY_BYTES]
                remaining = max(0, NETWORK_JSON_MAX_TOTAL_BYTES - network_state["total_bytes"])
                if len(stored) > remaining:
                    stored = stored[:remaining]
                    truncated = True
                text = stored.decode("utf-8", errors="replace")
                entry = {"url": response.url, "status": int(response.status)}
                if truncated:
                    entry["text"] = text
                    entry["truncated"] = True
                    network_state["truncated"] = True
                else:
                    try:
                        entry["json"] = json.loads(text)
                    except (TypeError, ValueError):
                        entry["text"] = text
                network_entries.append(entry)
                network_seen[key] = entry
                network_state["total_bytes"] += len(stored)
                return entry
            except Exception:  # noqa: BLE001 - provenance capture must never break the run
                return None

        def _drain_network_pending():
            while network_pending:
                _capture_network_response(network_pending.pop(0))

        def _network_request_finished(request):
            """Queue completed JSON responses; bodies are read outside Playwright's event callback."""
            try:
                if request.resource_type not in NETWORK_JSON_RESOURCE_TYPES:
                    return
                response = request.response()
                if response is None or not _json_content_type(response.headers.get("content-type")):
                    return
                if not _network_json_same_site(response.url, page.url):
                    return
                if len(network_pending) >= NETWORK_JSON_MAX_RESPONSES:
                    network_state["truncated"] = True
                else:
                    network_pending.append(response)
            except Exception:  # noqa: BLE001
                pass

        page.on("requestfinished", _network_request_finished)
        network_listener = _network_request_finished

        def _network_response_matches(response, url_contains):
            try:
                needle = str(url_contains or "").casefold()
                return (response.request.resource_type in NETWORK_JSON_RESOURCE_TYPES
                        and _json_content_type(response.headers.get("content-type"))
                        and _network_json_same_site(response.url, page.url)
                        and (not needle or needle in response.url.casefold()))
            except Exception:  # noqa: BLE001
                return False

        def _network_response_result(response):
            """Detached JSON/text data returned to the script; trusted evidence is captured only by the listener."""
            try:
                raw = response.body() or b""
            except Exception as e:  # noqa: BLE001
                raise RuntimeError(f"NETWORK_JSON: response body could not be read: {type(e).__name__}") from e
            truncated = len(raw) > NETWORK_JSON_MAX_BODY_BYTES
            text = raw[:NETWORK_JSON_MAX_BODY_BYTES].decode("utf-8", errors="replace")
            if truncated:
                return text
            try:
                return json.loads(text)
            except (TypeError, ValueError):
                return text

        def _network_json_impl(active_page, url_contains=None, action=None, timeout_ms=10000):
            """Return a same-site JSON body, optionally after running an action that triggers it."""
            _note_call("rt", "network_json")  # a same-site read of the page's own fetched data
            if active_page is not page:
                raise ValueError("UNTRUSTED_PAGE_OBJECT")
            if action is not None and not callable(action):
                raise RuntimeError("NETWORK_JSON: action must be callable")
            needle = str(url_contains or "").casefold()
            if action is None:
                _drain_network_pending()
                for entry in reversed(network_entries):
                    if not needle or needle in str(entry.get("url") or "").casefold():
                        return _network_entry_result(entry)
            # The wait is bound to the runtime-owned page, never to a caller-supplied stand-in.  The listener
            # alone writes network_entries; this helper only returns the body it observed to the script.
            with page.expect_response(
                    lambda response: _network_response_matches(response, url_contains),
                    timeout=timeout_ms) as waiting:
                if action is not None:
                    action()
            return _network_response_result(waiting.value)

        _dl_finish()  # a fresh, empty download sandbox per run
        run_globals = getattr(run, "__globals__", globals())
        missing = object()
        old_record = run_globals.get("record_evidence", missing)
        old_compute = run_globals.get("computed_answer", missing)
        old_network_json = run_globals.get("network_json", missing)
        run_globals["record_evidence"] = _trusted_read(evidence_record)  # fixed read of a visible quote
        run_globals["computed_answer"] = evidence_compute
        run_globals["network_json"] = _network_json_impl

        def _cookie_snapshot():
            return {(c["name"], c.get("domain", ""), c.get("path", "")): c.get("value") for c in ctx.cookies()}

        def _http_page():
            return page.url.startswith(("http://", "https://"))

        snapshots_by_url = {}
        snapshot_sizes = {}
        snapshot_total = {"chars": 0, "truncated": False}

        def _snapshot_size(snap):
            size = len(snap.get("url") or "") + len(snap.get("title") or "") + len(snap.get("text") or "")
            size += sum(len(value) for value in snap.get("attributes") or [])
            for detail in snap.get("attribute_details") or []:
                if isinstance(detail, (list, tuple)):
                    size += sum(len(str(part)) for part in detail[:3])
            for link in snap.get("links") or []:
                if isinstance(link, (list, tuple)) and len(link) >= 2:
                    size += len(str(link[0])) + len(str(link[1]))
                elif isinstance(link, str):
                    size += len(link)
            return size

        def _read_page_snapshot():
            if not _http_page():
                return None
            url = _nav_url(page.url)
            if not url:
                return None
            try:
                with _effect_suspended():  # harness-owned provenance capture, not the script acting
                    data = page.evaluate(PAGE_TEXT_JS) or {}
            except Exception:  # noqa: BLE001 - a page can disappear while a navigation event is being handled
                return None
            if not isinstance(data, dict):
                return None
            newline = chr(10)
            headings = newline.join(" ".join(str(h).split()) for h in data.get("headings") or [] if str(h).strip())
            body = str(data.get("text") or "")
            text = ((headings + newline + body) if headings and body.strip() else (headings or body))
            truncated = bool(data.get("capture_truncated"))
            try:
                raw_length = int(data.get("text_length") or len(body))
            except (TypeError, ValueError):
                raw_length = len(body)
            if raw_length > len(body) or len(text) > PAGE_SNAPSHOT_TEXT_CHARS:
                truncated = True
            text = text[:PAGE_SNAPSHOT_TEXT_CHARS]
            title = str(data.get("title") or "")
            if len(title) > 500:
                title = title[:500]
                truncated = True
            attributes = []
            for value in data.get("attributes") or []:
                if len(attributes) >= 400:
                    truncated = True
                    break
                if isinstance(value, str) and value and len(value) <= 500:
                    attributes.append(value)
                else:
                    truncated = True
            attribute_details = []
            for detail in data.get("attribute_details") or []:
                if len(attribute_details) >= 400:
                    truncated = True
                    break
                if (isinstance(detail, (list, tuple)) and len(detail) >= 3
                        and all(isinstance(part, str) for part in detail[:3]) and len(detail[2]) <= 500):
                    attribute_details.append([detail[0][:40], detail[1][:40], detail[2]])
                else:
                    truncated = True
            links = []
            for item in data.get("links") or []:
                if len(links) >= 300:
                    truncated = True
                    break
                if (isinstance(item, (list, tuple)) and len(item) >= 2 and isinstance(item[1], str)
                        and len(item[1]) <= 1200):
                    links.append([str(item[0])[:80], item[1]])
                else:
                    truncated = True
            return {"url": url, "title": title, "text": text, "attributes": attributes,
                    "attribute_details": attribute_details, "links": links, "truncated": truncated}

        def _capture_page_snapshot(force=False):
            url = _nav_url(page.url)
            if not url:
                return None
            if not force and url in snapshots_by_url:
                return snapshots_by_url[url]
            snap = _read_page_snapshot()
            if snap is None:
                return None
            size = _snapshot_size(snap)
            old_size = snapshot_sizes.get(url, 0)
            new_total = snapshot_total["chars"] - old_size + size
            if len(snapshots_by_url) >= 50 and url not in snapshots_by_url or new_total > PAGE_SNAPSHOT_TOTAL_CHARS:
                snapshot_total["truncated"] = True
                return snapshots_by_url.get(url)
            snapshots_by_url[url] = snap
            snapshot_sizes[url] = size
            snapshot_total["chars"] = new_total
            return snap

        def _snapshot_domcontentloaded():
            _capture_page_snapshot()

        def _snapshot_load():
            _capture_page_snapshot(force=True)

        page.on("domcontentloaded", _snapshot_domcontentloaded)
        page.on("load", _snapshot_load)
        snapshot_listeners.extend((("domcontentloaded", _snapshot_domcontentloaded), ("load", _snapshot_load)))
        try:
            page._atlas_capture_snapshot = lambda: _capture_page_snapshot(force=True)
        except Exception:  # noqa: BLE001
            pass
        _capture_page_snapshot(force=True)  # persistent sessions can start already sitting on their evidence page

        before_cookies = None
        before_storage = {"local": None, "session": None}
        before_url = before_text = before_controls = None
        initial_captured = {"done": False}

        def _capture_page_baseline():
            with _effect_suspended():  # harness-owned read, not the script acting
                _capture_page_baseline_inner()

        def _capture_page_baseline_inner():
            nonlocal before_url, before_text, before_controls
            if initial_captured["done"] or not _http_page():
                return
            try:
                before_storage["local"] = page.evaluate("() => Object.entries(localStorage)")
                before_storage["session"] = page.evaluate("() => Object.entries(sessionStorage)")
            except Exception:  # noqa: BLE001
                pass
            try:
                before_state = page.evaluate(MUTATION_STATE_JS) or {}
                before_url = page.url
                before_text = before_state.get("text")
                before_controls = before_state.get("controls")
                initial_captured["done"] = True
            except Exception:  # noqa: BLE001
                pass

        try:
            before_cookies = _cookie_snapshot()
        except Exception:  # noqa: BLE001
            pass
        _capture_page_baseline()
        page.on("domcontentloaded", _capture_page_baseline)
        _install_call_recorder()
        script_calls = _EFFECT.rec = []
        _EFFECT.request_audit = audit
        old_capture = getattr(_EFFECT, "snapshot_capture", missing)
        _EFFECT.snapshot_capture = lambda: _capture_page_snapshot()
        try:
            out["answer"] = run(page)
        except Exception as e:  # noqa: BLE001
            out["error"] = f"{type(e).__name__}: {str(e)[:400]}"
        finally:
            _EFFECT.request_audit = None
            _EFFECT.rec = None
            if old_capture is missing:
                with __import__("contextlib").suppress(Exception):
                    delattr(_EFFECT, "snapshot_capture")
            else:
                _EFFECT.snapshot_capture = old_capture
            out["script_calls"] = list(script_calls)
            with __import__("contextlib").suppress(Exception):
                page.remove_listener("domcontentloaded", _capture_page_baseline)
            if old_record is missing:
                run_globals.pop("record_evidence", None)
            else:
                run_globals["record_evidence"] = old_record
            if old_compute is missing:
                run_globals.pop("computed_answer", None)
            else:
                run_globals["computed_answer"] = old_compute
            if old_network_json is missing:
                run_globals.pop("network_json", None)
            else:
                run_globals["network_json"] = old_network_json

            mutations = []
            after_cookies = None
            try:
                after_cookies = _cookie_snapshot()
            except Exception:  # noqa: BLE001
                pass
            if before_cookies is not None and after_cookies is not None:
                changed_names = sorted({key[0] for key in set(before_cookies) | set(after_cookies)
                                        if before_cookies.get(key) != after_cookies.get(key)})
                if changed_names:
                    mutations.append({"kind": "cookie_change", "names": changed_names})

            def _storage_map(entries):
                try:
                    return {str(k): v for k, v in entries}
                except Exception:  # noqa: BLE001
                    return {}

            after_storage = {"local": None, "session": None}
            try:
                if _http_page():
                    after_storage["local"] = page.evaluate("() => Object.entries(localStorage)")
                    after_storage["session"] = page.evaluate("() => Object.entries(sessionStorage)")
            except Exception:  # noqa: BLE001
                pass
            for storage_key, scope in (("local", "localStorage"), ("session", "sessionStorage")):
                before_entries = before_storage.get(storage_key)
                after_entries = after_storage.get(storage_key)
                if before_entries is None or after_entries is None:
                    continue
                before_map = _storage_map(before_entries)
                after_map = _storage_map(after_entries)
                changed_keys = sorted(str(key) for key in set(before_map) | set(after_map)
                                      if before_map.get(key) != after_map.get(key))
                if changed_keys:
                    mutations.append({"kind": "storage_change", "scope": scope, "keys": changed_keys})

            after_url = after_text = after_controls = None
            try:
                if _http_page():
                    after_state = page.evaluate(MUTATION_STATE_JS) or {}
                    after_url = page.url
                    after_text = after_state.get("text")
                    after_controls = after_state.get("controls")
            except Exception:  # noqa: BLE001
                pass

            effect = str(env.get("ATLAS_EFFECT_CLASS") or "").strip().casefold()
            if (effect in ("session_write", "external_commit") and before_url and after_url == before_url
                    and after_text is not None and (after_text != before_text or after_controls != before_controls)):
                mutations.append({"kind": "dom_change", "url": page.url})
            if mutations:
                out["mutations"] = mutations
            dls = _dl_finish()
            if dls:
                out["downloads"] = dls
            evidence, computation = evidence_finish()
            if evidence:
                out["evidence"] = evidence
            if computation:
                out["computation"] = computation
            _drain_network_pending()
            if network_entries:
                out["network_json"] = json.loads(json.dumps(network_entries))
            if network_state["truncated"]:
                out["network_json_truncated"] = True
        _capture_page_snapshot(force=True)
        if snapshots_by_url:
            out["page_snapshots"] = list(snapshots_by_url.values())
        if snapshot_total["truncated"]:
            out["page_snapshots_truncated"] = True
        _finish_visited_urls()
        out["final_url"] = page.url
        try:
            # Same page read as the CU harness (headings first, then main||body innerText, 200,000 chars =
            # PAGE_TEXT_GRADE_CAP) so both arms are graded on identical text. Prompts cap it themselves
            # (scriptgen.observe_text).
            d = page.evaluate(PAGE_TEXT_JS)
            NL = chr(10)
            heading_list = [" ".join(str(h).split()) for h in d.get("headings") or [] if str(h).strip()]
            heads = NL.join(heading_list)
            body = d.get("text", "")
            out["final_text"] = ((heads + NL + body) if heads and body.strip() else (heads or body))[:200000]
            if heading_list:
                out["final_headings"] = heading_list[:24]
            # Target identity uses only this single primary heading (scriptgen._primary_heading), never the list.
            out["final_primary_heading"] = " ".join(str(d.get("primary_heading") or "").split())
            if d.get("row_texts"):
                out["final_row_texts"] = d["row_texts"][:300]
            if d.get("block_texts"):
                out["final_block_texts"] = d["block_texts"][:300]
            if d.get("results_text"):
                out["final_results_text"] = str(d["results_text"])[:20000]
            if d.get("inputs"):
                out["final_inputs"] = d["inputs"]
            if d.get("attributes"):
                out["final_attributes"] = d["attributes"]
            if d.get("attribute_details"):
                out["final_attribute_details"] = d["attribute_details"]
            if d.get("links"):
                out["final_links"] = d["links"]
            # Long pages: the answer can sit past the 200,000-char read. Keep the body text around it for Atlas's own
            # grounding (full_text). Graders keep using final_text, so grading is unchanged.
            ans = out.get("answer")
            if isinstance(ans, dict):
                raw_vals = list(ans.values())
            elif isinstance(ans, list):
                raw_vals = []
                for rec in ans:
                    if isinstance(rec, dict):
                        raw_vals.extend(v for v in rec.values() if isinstance(v, str))
                    elif isinstance(rec, str):
                        raw_vals.append(rec)
            else:
                raw_vals = [ans]
            vals = [str(v).strip() for v in raw_vals if v is not None]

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
        if document_responses:
            out["document_responses"] = [dict(row) for row in document_responses]
        if document_responses_truncated["value"]:
            out["document_responses_truncated"] = True
        if final_document_response["value"]:
            out["final_document_response"] = dict(final_document_response["value"])
        external_block = external_block_from_documents(
            document_responses, title=out.get("final_title") or "", text=out.get("final_text") or "",
            final_document=final_document_response["value"])
        if external_block:
            out["external_block"] = external_block
        ans = out.get("answer")
        if isinstance(ans, (str, int, float)) and not isinstance(ans, bool) and str(ans).strip():
            with __import__("contextlib").suppress(Exception):
                contexts = page.evaluate(ANSWER_CONTEXT_JS, str(ans))
                if isinstance(contexts, list) and contexts:
                    out["final_answer_contexts"] = {"answer": str(ans), "contexts": contexts[:40]}
        elif isinstance(ans, dict):
            field_contexts = []
            for field, value in _dict_answer_context_values(ans):
                with __import__("contextlib").suppress(Exception):
                    contexts = page.evaluate(ANSWER_CONTEXT_JS, {"answer": value, "allowProse": False})
                    if isinstance(contexts, list) and contexts:
                        field_contexts.append({"field": field, "value": value, "contexts": contexts[:12]})
            if field_contexts:
                with __import__("contextlib").suppress(Exception):
                    out["final_answer_contexts"] = {
                        "answer": __import__("copy").deepcopy(ans),
                        "fields": field_contexts,
                    }
        with __import__("contextlib").suppress(Exception):
            page.evaluate("() => 0")  # a round trip, so a pending __atlasCommitBlocked callback has been delivered
        if host_blocked:
            out["host_policy_blocked"] = True
            out["host_policy_blocked_urls"] = list(host_blocked[:8])
            out["answer"] = None
            out["error"] = ("HOST_POLICY_BLOCKED: operator host policy blocked an outbound browser request to "
                            f"{host_blocked[0]!r}")
        if write_allowance is not None and write_budget.get("over"):
            out["approval_overrun"] = True
            out["external_write_count"] = int(write_budget.get("count") or 0)
            out["answer"] = None
            out["error"] = ("APPROVAL_OVERRUN: max_external_operations reached; "
                            "further same-site external writes were aborted")
        if blocked:
            out["answer"] = None
            out["error"] = (f"COMMIT_BLOCKED: Atlas never confirms, books, pays or checks out; the click on "
                            f"{blocked[0]!r} was cancelled. Stop on the availability / cart / review page.")
    finally:
        if getattr(ctx, "_atlas_write_budget_sink", None) is write_budget:
            ctx._atlas_write_budget_sink = None
        if persistent and keep_open:
            _set_session_parked(ctx, True)  # failure propagates to worker._serve, which drops the session
        if nav_listener is not None:
            with __import__("contextlib").suppress(Exception):
                page.remove_listener("framenavigated", nav_listener)
        for event_name, listener in snapshot_listeners:
            with __import__("contextlib").suppress(Exception):
                page.remove_listener(event_name, listener)
        with __import__("contextlib").suppress(Exception):
            delattr(page, "_atlas_capture_snapshot")
        for name, listener in (("request", audit.observe), ("response", audit.response)):
            with __import__("contextlib").suppress(Exception):
                ctx.remove_listener(name, listener)
        ctx._atlas_request_audit = None
        if response_listener is not None:
            with __import__("contextlib").suppress(Exception):
                page.remove_listener("response", response_listener)
        with __import__("contextlib").suppress(Exception):
            delattr(page, "_atlas_record_document_response")
        if network_listener is not None:
            with __import__("contextlib").suppress(Exception):
                page.remove_listener("requestfinished", network_listener)
        if getattr(ctx, "_atlas_host_blocked_sink", None) is host_blocked:
            ctx._atlas_host_blocked_sink = None
        if getattr(ctx, "_atlas_blocked_sink", None) is blocked:
            ctx._atlas_blocked_sink = None
        if getattr(ctx, "_atlas_form_nav_sink", None) is form_nav_events:
            ctx._atlas_form_nav_sink = None
        if not persistent or not keep_open:
            ctx.close()
    out["session_alive"] = bool(persistent and keep_open and page is not None and not page.is_closed())
    return out
# --- end helpers ---
