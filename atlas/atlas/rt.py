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

# Compact DOM helper library injected into every page. It intentionally exposes plain-data,
# read-only extraction primitives: safe text conversion, rowspan/colspan-aware table matrices,
# key/value rows, preformatted lines and structural outlines. Model scripts normally use the
# Python wrappers below; custom in-page JS may use window.__atlasDom.text(value) for safe strings.
ATLAS_DOM_API_JS = r"""(() => {
  if (window.__atlasDom) return window.__atlasDom;
  const norm = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  const text = (v) => {
    try {
      if (v == null) return '';
      if (typeof v === 'string') return norm(v);
      if (typeof v === 'number' || typeof v === 'boolean') return norm(String(v));
      if (Array.isArray(v)) return norm(v.map(text).filter(Boolean).join(' '));
      if (typeof v.innerText === 'string' || typeof v.textContent === 'string') return norm(v.innerText || v.textContent);
      return norm(String(v));
    } catch (_) { return ''; }
  };
  const esc = (s) => (window.CSS && CSS.escape) ? CSS.escape(String(s)) : String(s).replace(/[^A-Za-z0-9_-]/g, '\\$&');
  const cssPath = (el) => {
    if (!el || el.nodeType !== 1) return '';
    const parts = [];
    while (el && el.nodeType === 1 && parts.length < 5) {
      const tag = el.tagName.toLowerCase();
      let part = tag;
      if (el.id) part += '#' + esc(el.id);
      else {
        const cls = [...el.classList].filter((x) => /^[A-Za-z_][A-Za-z0-9_-]*$/.test(x)).slice(0, 2);
        if (cls.length) part += cls.map((x) => '.' + esc(x)).join('');
        const p = el.parentElement;
        if (p) {
          const same = [...p.children].filter((x) => x.tagName === el.tagName);
          if (same.length > 1) part += `:nth-of-type(${same.indexOf(el) + 1})`;
        }
      }
      parts.unshift(part);
      if (el.id) break;
      el = el.parentElement;
    }
    return parts.join(' ');
  };
  const matrix = (table) => {
    const grid = [];
    [...(table.rows || [])].forEach((tr, ri) => {
      if (!grid[ri]) grid[ri] = [];
      let ci = 0;
      [...(tr.cells || [])].forEach((cell) => {
        while (grid[ri][ci] !== undefined) ci++;
        const rs = Math.min(Math.max(cell.rowSpan || 1, 1), 30), cs = Math.min(Math.max(cell.colSpan || 1, 1), 30);
        const val = text(cell);
        for (let r = 0; r < rs; r++) {
          const rr = ri + r;
          if (!grid[rr]) grid[rr] = [];
          for (let c = 0; c < cs; c++) grid[rr][ci + c] = val;
        }
        ci += cs;
      });
    });
    const width = Math.max(0, ...grid.map((row) => row.length));
    return grid.map((row) => Array.from({length: width}, (_x, i) => row[i] || ''));
  };
  const tableList = () => [...document.querySelectorAll('table')];
  const headerInfo = (table, rows) => {
    let n = 0;
    const headRows = table.tHead ? table.tHead.rows.length : 0;
    if (headRows) n = Math.min(headRows, rows.length);
    else if (table.rows && table.rows[0] && [...table.rows[0].cells].every((c) => c.tagName === 'TH')) n = 1;
    if (!n) return {count: 0, headers: []};
    const width = Math.max(0, ...rows.map((r) => r.length));
    const headers = [];
    const firstHeaderValues = [...new Set((rows[0] || []).filter(Boolean))];
    const spanningTitleRow = n > 1 && firstHeaderValues.length === 1;
    for (let c = 0; c < width; c++) {
      const vals = [];
      for (let r = spanningTitleRow ? 1 : 0; r < n; r++) if (rows[r] && rows[r][c] && !vals.includes(rows[r][c])) vals.push(rows[r][c]);
      headers.push(vals.join(' '));
    }
    return {count: n, headers};
  };
  const nearestHeading = (el) => {
    let cur = el;
    while (cur) {
      for (let sib = cur.previousElementSibling; sib; sib = sib.previousElementSibling) {
        const h = sib.matches && sib.matches('h1,h2,h3,h4') ? sib : (sib.querySelector && sib.querySelector('h1,h2,h3,h4'));
        if (h && text(h)) return text(h);
      }
      cur = cur.parentElement;
    }
    return '';
  };
  const tableInfo = (table, index) => {
    const rows = matrix(table).filter((r) => r.some(Boolean));
    const hi = headerInfo(table, rows);
    return {index, selector: cssPath(table), row_count: rows.length, column_count: Math.max(0, ...rows.map((r) => r.length)),
            headers: hi.headers, header_rows: hi.count, heading: nearestHeading(table), sample_rows: rows.slice(hi.count, hi.count + 3)};
  };
  const resolveTable = (which) => {
    const tables = tableList();
    if (typeof which === 'number') return {table: tables[which] || null, index: which, tables};
    const sel = which ? String(which) : '';
    const table = sel ? document.querySelector(sel) : tables[0];
    return {table, index: table ? tables.indexOf(table) : -1, tables};
  };
  const tableData = (which = 0, opts = {}) => {
    const got = resolveTable(which);
    if (!got.table) return {error: 'TABLE_MISSING', observed_tables: tableList().slice(0, 20).map((t, i) => tableInfo(t, i))};
    const rows = matrix(got.table).filter((r) => r.some(Boolean));
    const hi = headerInfo(got.table, rows);
    const maxRows = Math.max(1, Math.min((opts && opts.maxRows) || 2000, 5000));
    const width = Math.max(0, ...rows.map((r) => r.length));
    const keys = [];
    for (let c = 0; c < width; c++) {
      let key = (hi.headers[c] || '').toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_|_$/g, '') || `col${c}`;
      if (keys.includes(key)) key = `${key}_${c}`;
      keys.push(key);
    }
    const body = rows.slice(hi.count);
    const records = body.map((row) => Object.fromEntries(row.map((v, i) => [keys[i] || `col${i}`, v])));
    return {index: got.index, selector: cssPath(got.table), row_count: rows.length, column_count: width,
            header_rows: hi.count, headers: hi.headers, rows: rows.slice(0, maxRows), records: records.slice(0, maxRows),
            heading: nearestHeading(got.table)};
  };
  const tableKvRows = (table) => {
    const rows = [];
    [...(table.rows || [])].forEach((tr) => {
      const cells = [...(tr.cells || [])];
      if (cells.length !== 2) return;
      const key = text(cells[0]), val = text(cells[1]);
      const labelish = cells[0].tagName === 'TH' || /[:：]$/.test(key) || !!cells[0].querySelector('label,strong,b');
      if (key && val && labelish) rows.push([key, val]);
    });
    return rows.slice(0, 80);
  };
  const kvBlocks = () => {
    const out = [];
    tableList().slice(0, 30).forEach((t, i) => {
      const rows = tableKvRows(t);
      if (rows.length >= 2) out.push({type: 'table', index: i, selector: cssPath(t), n_rows: rows.length, rows: rows.slice(0, 14)});
    });
    [...document.querySelectorAll('dl')].slice(0, 10).forEach((dl, i) => {
      const rows = [];
      [...dl.children].forEach((child) => {
        if (child.tagName !== 'DT') return;
        let dd = child.nextElementSibling;
        while (dd && dd.tagName !== 'DD') dd = dd.nextElementSibling;
        if (dd && text(child) && text(dd)) rows.push([text(child), text(dd)]);
      });
      if (rows.length) out.push({type: 'dl', index: i, selector: cssPath(dl), n_rows: rows.length, rows: rows.slice(0, 14)});
    });
    return out.slice(0, 8);
  };
  const preLines = (which = 0, opts = {}) => {
    const pres = [...document.querySelectorAll('pre')];
    let el = null, index = -1;
    if (typeof which === 'number') { el = pres[which] || null; index = which; }
    else if (which) { el = document.querySelector(String(which)); index = pres.indexOf(el); }
    else { el = pres[0] || null; index = 0; }
    if (!el) return {error: 'PRE_MISSING', pre_count: pres.length};
    const raw = String(el.textContent || '').replace(/\r\n?/g, '\n').replace(/^\n+|\n+$/g, '');
    const lines = raw ? raw.split('\n') : [];
    const limit = Math.max(1, Math.min((opts && opts.limit) || 600, 2000));
    return {index, selector: cssPath(el), line_count: lines.length, lines: lines.slice(0, limit)};
  };
  const findLabelValue = (label) => {
    const needle = norm(label).toLowerCase();
    const labels = [];
    for (const block of kvBlocks()) {
      for (const pair of block.rows) {
        const key = norm(pair[0]);
        if (key) labels.push(key);
        const low = key.toLowerCase();
        if (low === needle || low.includes(needle) || needle.includes(low)) return {value: pair[1], label: pair[0], selector: block.selector};
      }
    }
    return {value: null, labels: labels.slice(0, 80)};
  };
  const outline = () => ({
    title: norm(document.title),
    url: location.href,
    headings: [...document.querySelectorAll('h1,h2,h3,h4')].slice(0, 24).map((h) => ({text: text(h), sel: cssPath(h)})).filter((h) => h.text),
    tables: tableList().slice(0, 18).map((t, i) => tableInfo(t, i)),
    kv_tables: kvBlocks(),
    pre_blocks: [...document.querySelectorAll('pre')].slice(0, 3).map((p, i) => preLines(i, {limit: 40})).filter((p) => !p.error),
  });
  const api = {text, cssPath, matrix, tableData, tableInfo, kvBlocks, preLines, findLabelValue, outline};
  api.tableRecords = (which = 0, opts = {}) => {
    const d = tableData(which, opts);
    return d.error ? d : d.records;
  };
  window.__atlasDom = api;
  return api;
})()"""

ATLAS_DOM_CALL_JS = "([method, args]) => (" + ATLAS_DOM_API_JS + ")[method](...(args || []))"

LINKS_JS = r"""([sel]) => [...document.querySelectorAll(sel)].map((a) => ({
  href: a.href, text: (a.innerText || a.textContent || '').replace(/\s+/g, ' ').trim(), title: a.getAttribute('title') || '' }))"""


# Script-action recorder. While a model script runs, every public Playwright call it makes outside
# READ_ONLY_CALLS is listed in the run result's `script_calls` (clicks, hovers, typing, evaluate, screenshots,
# request contexts, navigation incl. reloads). The receipt carries them as `script_actions`, so a grader can tell a
# reread that only read from one that reloaded or re-clicked. Harness-owned reads suspend recording per greenlet.
_EFFECT = __import__("threading").local()
_RECORD_OBS = __import__("threading").local()
_RECORD_KINDS = frozenset({"url_path", "url_query", "hash_route", "dom_selector", "heading", "record_field"})
_FORBIDDEN_RECORD_TOKENS = frozenset({"row", "donor_url"})
_PAGINATION_QUERY_KEYS = frozenset({"limit", "per_page", "page_size", "offset", "cursor", "sort", "order", "dir", "page"})


def _canonical_record_url(url):
    """Stable record URL identity aligned with compass.plan_cache, except non-route anchors are omitted.

    Query parameters stay ordered (duplicates included), hash-route queries are parsed the same way, and
    ordinary ``#section`` anchors are view state rather than record identity.
    """
    try:
        parts = urllib.parse.urlparse(str(url or "").strip())
        port = parts.port
    except (TypeError, ValueError):
        return ""
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password:
        return ""
    host = parts.hostname.lower().rstrip(".")
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    if port is not None and not (scheme == "http" and port == 80) and not (scheme == "https" and port == 443):
        host = f"{host}:{port}"
    query = urllib.parse.urlencode(urllib.parse.parse_qsl(parts.query, keep_blank_values=True), doseq=True)
    fragment = ""
    raw_fragment = parts.fragment
    if raw_fragment.startswith(("/", "!/")):
        route_path, sep, route_query = raw_fragment.partition("?")
        fragment = route_path
        if sep:
            fragment += "?" + urllib.parse.urlencode(
                urllib.parse.parse_qsl(route_query, keep_blank_values=True), doseq=True)
    return urllib.parse.urlunparse((scheme, host, parts.path or "/", "", query, fragment))


def _clean_record_binding(row):
    """One JSON-safe record binding that obeys the leaf contract's hard exclusions, or None."""
    if not isinstance(row, dict):
        return None
    param = str(row.get("param") or "").strip()
    kind = str(row.get("kind") or "").strip()
    locator = str(row.get("locator") or "").strip()
    if not param or not locator or kind not in _RECORD_KINDS:
        return None
    if kind in _FORBIDDEN_RECORD_TOKENS or locator.casefold() in _FORBIDDEN_RECORD_TOKENS:
        return None
    if kind in {"url_query", "hash_route"} and locator.casefold() in _PAGINATION_QUERY_KEYS:
        return None
    try:
        value = json.loads(json.dumps(row.get("value")))
    except (TypeError, ValueError, RecursionError):
        return None
    return {"param": param, "value": value, "kind": kind, "locator": locator[:240]}


def _record_selector_locator(selector):
    """The strongest stable selector token in a read helper's selector: its #id when present."""
    text = " ".join(str(selector or "").split())
    if not text:
        return ""
    match = re.search(r"#(-?[A-Za-z_][A-Za-z0-9_-]*)", text)
    if match:
        return "#" + match.group(1)
    if "[data-" in text or re.search(r"(?:^|[\s>+~(])table(?:[\s>+~[.#:]|$)", text, re.I):
        return text[:240]
    return ""


def _selector_param_match(selector, value):
    """Whether a scalar slot value names the #id/data selector that was read (table1 -> #table1)."""
    sel = str(selector or "")
    raw = " ".join(str(value or "").split())
    if not sel or not raw:
        return False
    words = re.findall(r"[a-z0-9]+", raw.casefold())
    forms = {raw, raw.casefold(), "-".join(words), "_".join(words), "".join(words)}
    forms = {x for x in forms if x}
    for match in re.finditer(r"#(-?[A-Za-z_][A-Za-z0-9_-]*)", sel):
        ident = match.group(1)
        if ident in forms or ident.casefold() in forms:
            return True
    for attr, attr_value in re.findall(r"\[\s*(data-[A-Za-z0-9_-]+)(?:\s*=\s*['\"]?([^'\"]+)['\"]?)?\s*\]", sel):
        if attr_value and (attr_value in forms or attr_value.casefold() in forms):
            return True
        if not attr_value and raw.casefold() == attr.casefold():
            return True
    return False


def _note_dom_selector(selector):
    """Record a successful targeted DOM read with the active run's collector, when one is installed."""
    locator = _record_selector_locator(selector)
    recorder = getattr(_RECORD_OBS, "dom_selector", None)
    if locator and callable(recorder):
        try:
            recorder(str(selector), locator)
        except Exception:  # noqa: BLE001 - record provenance must never break the script
            pass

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
    _note_dom_selector(selector)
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
def read_list(page, item_selector, fields, limit=500):
    items = ev(page, LIST_JS, [item_selector, _normalize_list_fields(fields), limit])
    if not items:
        raise RuntimeError(f"SELECTOR_MISSING: list {item_selector}")
    _note_dom_selector(item_selector)
    return items


@_trusted_read
def read_results_list(page, item_selector, fields, results_selector=None, limit=500):
    """Read a results list while distinguishing a trusted empty result set from a missing container."""
    try:
        cap = max(0, min(int(limit or 500), 500))
    except (TypeError, ValueError):
        cap = 100
    items = ev(page, RESULT_LIST_JS, [item_selector, _normalize_list_fields(fields), results_selector, cap])
    if items is None:
        missing = f"results container {results_selector}" if results_selector else "page body/main landmark"
        raise RuntimeError(f"SELECTOR_MISSING: {missing}")
    _note_dom_selector(results_selector or item_selector)
    return items


@_trusted_read
def read_kv(page, selector, key=None):
    kv = ev(page, KV_JS, [selector])
    if kv is None:
        raise RuntimeError(f"SELECTOR_MISSING: {selector}")
    _note_dom_selector(selector)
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


def _dom_call(page, method, *args):
    return ev(page, ATLAS_DOM_CALL_JS, [method, list(args)])


@_trusted_read
def dom_outline(page):
    """Compact structural outline of the current page: headings, tables, kv blocks and pre blocks."""
    data = _dom_call(page, "outline")
    if not isinstance(data, dict):
        raise RuntimeError("DOM outline unavailable")
    return data


@_trusted_read
def read_table(page, table=0, max_rows=2000):
    """Read a table as exact visible text: headers, rows, rowspan/colspan-expanded matrix, and records.

    `table` is either a zero-based table index or a CSS selector. Headerless tables use col0,
    col1, ... in records; use rows/matrix positions when the page has no real header row.
    """
    data = _dom_call(page, "tableData", table, {"maxRows": max_rows})
    if not isinstance(data, dict):
        raise RuntimeError("TABLE_MISSING: no table data returned")
    if data.get("error"):
        observed = [
            {"index": t.get("index"), "selector": t.get("selector"), "headers": t.get("headers"),
             "row_count": t.get("row_count"), "heading": t.get("heading")}
            for t in (data.get("observed_tables") or [])[:12]
        ]
        raise RuntimeError(f"TABLE_MISSING: {table!r}; observed tables: {json.dumps(observed, ensure_ascii=False)[:1200]}")
    if data.get("selector"):
        _note_dom_selector(data["selector"])
    return data


@_trusted_read
def table_records(page, table=0, max_rows=2000):
    """Return row dicts from read_table; project/rename fields before using them as final answers."""
    return list((read_table(page, table, max_rows=max_rows).get("records") or []))


@_trusted_read
def find_label_value(page, label):
    """Find a value in table/dl key-value rows using exact-then-contains label matching."""
    data = _dom_call(page, "findLabelValue", label)
    if isinstance(data, dict) and data.get("value") not in (None, ""):
        return data["value"]
    labels = data.get("labels") if isinstance(data, dict) else []
    raise RuntimeError(f"KEY_MISSING: {label!r}; observed key/value labels: {json.dumps(labels[:30], ensure_ascii=False)[:700]}")


@_trusted_read
def read_pre_lines(page, which=0, limit=600):
    """Read a preformatted block as lines with whitespace/column positions preserved."""
    data = _dom_call(page, "preLines", which, {"limit": limit})
    if isinstance(data, dict) and data.get("error"):
        raise RuntimeError(f"PRE_MISSING: {which!r}; page has {data.get('pre_count', 0)} pre block(s)")
    if not isinstance(data, dict) or not isinstance(data.get("lines"), list):
        raise RuntimeError(f"PRE_MISSING: {which!r}")
    if data.get("selector"):
        _note_dom_selector(data["selector"])
    return data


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


def _download_in_scope(url, scope_host):
    """Whether a direct-download URL/redirect stays inside the caller-derived host scope."""
    if not scope_host:
        return True
    try:
        netloc = urllib.parse.urlsplit(str(url or "")).netloc
    except ValueError:
        return False
    return bool(netloc) and _host_key(netloc) == _host_key(scope_host)


def _download_confined(page, url, max_bytes=None, scope_host="", capture=False):
    """Shared confined GET implementation for link and direct-document downloads.

    Every redirect hop is scheme/credential checked, DNS resolution and the connected peer are pinned to public
    addresses, the response is size-capped, and bytes land only in the per-run sandbox. When scope_host is given,
    the initial URL and every redirect hop must stay on that host key."""
    import hashlib
    import os
    import tempfile
    if len(_DL_STATE["records"]) >= DOWNLOAD_MAX_FILES:
        raise RuntimeError(f"DOWNLOAD_BLOCKED: at most {DOWNLOAD_MAX_FILES} downloads per run")
    _check_url(url)
    if scope_host and not _download_in_scope(url, scope_host):
        raise RuntimeError("DOWNLOAD_BLOCKED: URL is outside the allowed host scope")
    cap = min(int(max_bytes or DOWNLOAD_MAX_BYTES), DOWNLOAD_MAX_BYTES)

    class ScopedRedirect(_SafeRedirect):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            _check_url(newurl)
            if scope_host and not _download_in_scope(newurl, scope_host):
                raise RuntimeError("DOWNLOAD_BLOCKED: redirect outside the allowed host scope")
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), ScopedRedirect(), _CheckedHTTP(),
                                         _CheckedHTTPS())
    ref = urllib.parse.urlsplit(str(getattr(page, "url", "") or ""))
    hdrs = {"User-Agent": UA}
    if ref.scheme in ("http", "https") and ref.netloc:
        hdrs["Referer"] = f"{ref.scheme}://{ref.netloc}/"
    req = urllib.request.Request(url, method="GET", headers=hdrs)
    deadline = time.monotonic() + DOWNLOAD_TIMEOUT_S
    with opener.open(req, timeout=DOWNLOAD_TIMEOUT_S) as resp:
        final_url = resp.geturl()
        if scope_host and not _download_in_scope(final_url, scope_host):
            raise RuntimeError("DOWNLOAD_BLOCKED: final URL is outside the allowed host scope")
        status = getattr(resp, "status", 200)
        if status != 200:
            raise RuntimeError(f"DOWNLOAD: HTTP {status}")
        clen = resp.length  # Content-Length is ignored by HTTPResponse for chunked transfers
        if clen is not None and clen > cap:
            raise RuntimeError(f"DOWNLOAD_BLOCKED: {clen} bytes is over the {cap}-byte cap")
        ctype_full = resp.headers.get("Content-Type") or ""
        ctype = ctype_full.split(";")[0].strip().lower()
        charset_m = re.search(r"(?:^|;)\s*charset\s*=\s*[\"']?([^;\s\"']+)", ctype_full, re.I)
        charset = charset_m.group(1).strip().lower() if charset_m else ""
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
        captured = bytearray() if capture else None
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
                    if captured is not None:
                        captured.extend(chunk)
                if clen is not None and size != clen:
                    raise RuntimeError(f"DOWNLOAD: incomplete response ({size} of {clen} bytes)")
        except BaseException:
            if os.path.exists(dest):
                os.remove(dest)
            raise
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    rec = {"filename": name, "extension": ext, "file_type": _sniff(head, ext, ctype), "content_type": ctype,
           "size_bytes": size, "sha256": h.hexdigest(), "url": url, "final_url": final_url}
    if charset:
        rec["charset"] = charset
    return rec, (bytes(captured) if captured is not None else None)


def download_file(page, link, max_bytes=None):
    _note_call("rt", "download_file")  # a network request
    """Download the document a link ON THE CURRENT PAGE points to (an <a href>, e.g. a PDF on an assets/CDN host).
    GET only; public http(s) hosts only (every redirect hop is checked); at most 25 MB; into a per-run sandbox
    directory that Atlas deletes after the run. Returns metadata read from the bytes and headers:
    {filename, extension, file_type (from magic bytes), content_type, size_bytes, sha256, url, final_url}.
    Atlas grounds these values against its own record of the download, not against the page."""
    if not isinstance(link, str):
        raise RuntimeError("DOWNLOAD_BLOCKED: pass the link's selector (a string), e.g. \"a:has-text('PDF')\"")
    loc = page.locator(link).first
    info = loc.evaluate("e => ({tag: e.tagName.toLowerCase(), href: e.href || ''})", timeout=10000)
    if info.get("tag") not in ("a", "area") or not info.get("href"):
        raise RuntimeError("DOWNLOAD_BLOCKED: download_file needs an <a href> element on the current page")
    rec, _data = _download_confined(page, info["href"], max_bytes=max_bytes)
    _DL_STATE["records"].append(dict(rec))
    return dict(rec)


DOWNLOAD_PARSE_MAX_BYTES = 2 * 1024 * 1024
DOWNLOAD_CONTENT_TEXT_CHARS = 200000
DOWNLOAD_CONTENT_VALUE_MAX_ITEMS = 2000
DOWNLOAD_CONTENT_VALUE_MAX_CHARS = 500


def _download_parse_kind(rec, requested):
    kind = str(requested or "auto").strip().lower()
    ext = str(rec.get("extension") or "").lower()
    ctype = str(rec.get("content_type") or "").lower()
    if kind in ("", "auto"):
        if ext in ("csv", "tsv", "json", "txt", "md"):
            kind = ext
        elif ctype == "text/csv":
            kind = "csv"
        elif ctype == "text/tab-separated-values":
            kind = "tsv"
        elif ctype == "application/json" or ctype.endswith("+json"):
            kind = "json"
        elif ctype.startswith("text/"):
            kind = "text"
    if kind == "txt":
        kind = "text"
    if kind not in {"csv", "tsv", "json", "text", "md"}:
        raise RuntimeError("DOWNLOAD_PARSE: parse must be one of auto, csv, tsv, json, text")
    if rec.get("file_type") in {"pdf", "zip", "ole", "png", "jpg", "gif", "unknown"} and kind != "text":
        raise RuntimeError(f"DOWNLOAD_PARSE: {rec.get('file_type')} bytes are not parseable {kind} text")
    return kind


def _append_download_value(values, seen, value, omitted):
    if len(values) >= DOWNLOAD_CONTENT_VALUE_MAX_ITEMS:
        omitted[0] += 1
        return
    if not isinstance(value, str):
        if isinstance(value, bool) or value is None or not isinstance(value, (int, float)):
            return
        value = str(value)
    if not value or len(value) > DOWNLOAD_CONTENT_VALUE_MAX_CHARS:
        omitted[0] += 1
        return
    key = value.casefold()
    if key in seen:
        return
    seen.add(key)
    values.append(value)


def _flatten_download_json_values(value, values, seen, omitted, depth=0):
    if depth > 30:
        omitted[0] += 1
        return
    if isinstance(value, dict):
        for key, child in value.items():
            _append_download_value(values, seen, str(key), omitted)
            _flatten_download_json_values(child, values, seen, omitted, depth + 1)
    elif isinstance(value, (list, tuple)):
        for child in value:
            _flatten_download_json_values(child, values, seen, omitted, depth + 1)
    else:
        _append_download_value(values, seen, value, omitted)


def _parse_download_bytes(rec, data, requested):
    """Decode and parse captured document bytes inside trusted runtime code.

    Returns (evidence_fields, public_fields). Evidence fields are bounded scalar values/prefixes measured before
    the sandbox is deleted; public rows/data/text are the script's convenient parsed view of the same bytes."""
    if data is None:
        raise RuntimeError("DOWNLOAD_PARSE: bytes were not captured")
    if len(data) > DOWNLOAD_PARSE_MAX_BYTES:
        raise RuntimeError(f"DOWNLOAD_PARSE: {len(data)} bytes is over the {DOWNLOAD_PARSE_MAX_BYTES}-byte parse cap")
    kind = _download_parse_kind(rec, requested)
    encoding = str(rec.get("charset") or "utf-8-sig")
    try:
        text = data.decode(encoding)
    except (LookupError, UnicodeDecodeError) as e:
        raise RuntimeError(f"DOWNLOAD_PARSE: bytes do not decode as {encoding}: {e}")
    values, seen, omitted = [], set(), [0]

    def note_values(iterable):
        for value in iterable:
            _append_download_value(values, seen, value, omitted)

    public = {}
    evidence = {"parse": kind}
    if kind in ("csv", "tsv"):
        import csv
        import io
        delimiter = "\t" if kind == "tsv" else ","
        rows = [list(row) for row in csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)]
        headers = list(rows[0]) if rows else []
        records = []
        if rows:
            keys = []
            for i, header in enumerate(headers):
                key = header.strip() or f"column_{i + 1}"
                if key in keys:
                    key = f"{key}_{i + 1}"
                keys.append(key)
            for row in rows[1:]:
                records.append({key: (row[i] if i < len(row) else "") for i, key in enumerate(keys)})
        note_values(cell for row in rows for cell in row)
        public.update(rows=rows, records=records)
        evidence.update(row_count=max(0, len(rows) - 1), column_count=max((len(row) for row in rows), default=0),
                        headers=headers[:80], delimiter=delimiter)
    elif kind == "json":
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError, RecursionError) as e:
            raise RuntimeError(f"DOWNLOAD_PARSE: invalid JSON: {e}")
        _flatten_download_json_values(parsed, values, seen, omitted)
        public["data"] = parsed
        evidence["json_root"] = type(parsed).__name__
    else:
        lines = text.splitlines()
        note_values(line for line in lines if line.strip())
        public["text"] = text
        evidence.update(line_count=len(lines))
    content_lines, lines_seen = [], set()
    for line in text.splitlines():
        if len(content_lines) >= 1000:
            break
        if not line.strip() or len(line) > DOWNLOAD_CONTENT_VALUE_MAX_CHARS:
            continue
        key = line.casefold()
        if key in lines_seen:
            continue
        lines_seen.add(key)
        content_lines.append(line)
    evidence["content_text"] = text[:DOWNLOAD_CONTENT_TEXT_CHARS]
    evidence["content_truncated"] = len(text) > DOWNLOAD_CONTENT_TEXT_CHARS
    evidence["content_lines"] = content_lines
    evidence["content_values"] = values
    if omitted[0]:
        evidence["content_values_omitted"] = omitted[0]
    return evidence, public


def _direct_download_scope(page):
    """Caller/page-derived host scope for a script-supplied direct URL; empty means fail closed."""
    allowed = _allowed_host()
    if allowed:
        return allowed
    try:
        ref = urllib.parse.urlsplit(str(getattr(page, "url", "") or ""))
    except Exception:  # noqa: BLE001
        return ""
    return ref.netloc if ref.scheme in ("http", "https") and ref.netloc else ""


def download_url(page, url, max_bytes=None, parse=None):
    """Download a script-supplied direct document URL through Atlas's audited confined-download channel.

    Unlike download_file (which follows a visible <a href>, possibly to a CDN), a script-supplied URL is confined
    to the task/page host scope and every redirect hop. With parse="csv"/"tsv"/"json"/"text" (or "auto"), the
    trusted runtime decodes the captured bytes, returns rows/records/data/text to the script, and records bounded
    byte-derived scalar values plus a bounded content prefix in the download receipt before the sandbox is deleted."""
    _note_call("rt", "download_url")  # a network request
    if not isinstance(url, str) or not url.strip():
        raise RuntimeError("DOWNLOAD_BLOCKED: pass the direct document URL as a string")
    url = url.strip()
    page_url = str(getattr(page, "url", "") or "")
    if not urllib.parse.urlsplit(url).scheme and page_url.startswith(("http://", "https://")):
        url = urllib.parse.urljoin(page_url, url)
    scope = _direct_download_scope(page)
    if not scope:
        raise RuntimeError("DOWNLOAD_BLOCKED: no allowed host scope for a direct URL")
    capture = parse is not None
    cap = max_bytes
    if capture:
        cap = min(int(max_bytes or DOWNLOAD_PARSE_MAX_BYTES), DOWNLOAD_PARSE_MAX_BYTES)
    rec, data = _download_confined(page, url, max_bytes=cap, scope_host=scope, capture=capture)
    rec["direct"] = True
    public = {}
    if capture:
        evidence, public = _parse_download_bytes(rec, data, parse)
        rec.update(evidence)
    import copy
    _DL_STATE["records"].append(copy.deepcopy(rec))  # canonical evidence is detached before model code can mutate it
    out = copy.deepcopy(rec)
    out.update(public)
    return out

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


# Batched long-page provenance: one DOM read and one IPC round trip for every missing answer value.  Matching is
# case-insensitive with whitespace folded, while the returned windows are verbatim slices of the original innerText.
ANSWER_AROUND_BATCH_JS = r"""(needles) => {
  const root = document.body || document.documentElement;
  const raw = root ? (root.innerText || root.textContent || "") : "";
  if (!raw || !Array.isArray(needles)) return {snippets: [], found: [], text_length: raw.length};
  const foldOne = (s) => String(s == null ? "" : s).replace(/\s+/g, " ").trim().toLowerCase();
  const wants = [];
  const seen = new Set();
  for (const item of needles) {
    const original = String(item == null ? "" : item).trim();
    const folded = foldOne(original);
    if (!original || !folded || seen.has(folded)) continue;
    seen.add(folded);
    wants.push({original, folded});
    if (wants.length >= 600) break;
  }
  const chars = [];
  const starts = [];
  const ends = [];
  let pendingSpace = false;
  let pos = 0;
  const push = (out, at, width) => {
    chars.push(out);
    starts.push(at);
    ends.push(at + width);
  };
  for (const ch of raw) {
    const width = ch.length;
    if (/\s/u.test(ch)) {
      pendingSpace = chars.length > 0;
    } else {
      if (pendingSpace) {
        push(" ", pos, 0);
        pendingSpace = false;
      }
      const lower = ch.toLowerCase();
      for (let j = 0; j < lower.length; j++) push(lower[j], pos, width);
    }
    pos += width;
  }
  const flat = chars.join("");
  const hits = [];
  const found = [];
  for (const want of wants) {
    const at = flat.indexOf(want.folded);
    if (at < 0) continue;
    const last = Math.min(at + want.folded.length - 1, starts.length - 1);
    const hitStart = starts[at];
    const hitEnd = ends[last];
    hits.push({start: hitStart, end: hitEnd, value: want.original});
    if (!found.includes(want.original)) found.push(want.original);
  }
  hits.sort((a, b) => a.start - b.start || a.end - b.end);
  const cap = 250000;
  const mergeGap = 24;
  const buildRanges = (radius) => {
    const rows = [];
    for (const hit of hits) {
      const start = Math.max(0, hit.start - radius);
      const end = Math.min(raw.length, hit.end + radius);
      if (end <= start) continue;
      const lastRow = rows[rows.length - 1];
      if (lastRow && start <= lastRow.end + mergeGap) {
        lastRow.end = Math.max(lastRow.end, end);
        if (!lastRow.values.includes(hit.value)) lastRow.values.push(hit.value);
      } else {
        rows.push({start, end, values: [hit.value]});
      }
    }
    return rows;
  };
  const rangeChars = (rows) => rows.reduce((total, row) => total + Math.max(0, row.end - row.start), 0);
  let merged = [];
  for (const radius of [260, 180, 120, 60, 0]) {
    merged = buildRanges(radius);
    if (rangeChars(merged) <= cap || radius === 0) break;
  }
  const snippets = [];
  let total = 0;
  for (const row of merged) {
    let text = raw.slice(row.start, row.end).replace(/^\s+|\s+$/g, "");
    if (!text) continue;
    if (total + text.length > cap) {
      const room = cap - total;
      if (room < 80) break;
      text = text.slice(0, room);
    }
    snippets.push(text);
    total += text.length;
    if (total >= cap) break;
  }
  return {snippets, text_length: raw.length};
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
    if (links.length >= 2500) { captureTruncated = true; break; }
    if (!vis(a)) continue;
    const href = a.href || a.getAttribute("href") || "";
    if (!href) continue;
    if (href.length > 1200) { captureTruncated = true; continue; }
    links.push([clean(a.innerText || a.textContent || "").slice(0, 80), href]);
  }
  const forms = [];
  for (const form of document.querySelectorAll("form")) {
    if (forms.length >= 10) break;
    if (!vis(form)) continue;
    const rawAction = form.getAttribute("action") || "";
    const resolvedAction = form.action || "";
    const method = (form.getAttribute("method") || "GET").toUpperCase();
    const formInputs = [];
    for (const inp of form.querySelectorAll("input, select, textarea")) {
      const itype = (inp.getAttribute("type") || "text").toLowerCase();
      if (itype === "password" || itype === "hidden") continue;
      const iname = inp.getAttribute("name") || "";
      if (iname) {
        formInputs.push(iname);
        const dk = "input\u0000name\u0000" + iname;
        if (!attrDetailSeen.has(dk)) { attrDetailSeen.add(dk); attributeDetails.push(["input", "name", iname]); }
        if (!attrSeen.has(iname)) { attrSeen.add(iname); attributes.push(iname); }
      }
    }
    if (rawAction) {
      const dk = "form\u0000action\u0000" + rawAction;
      if (!attrDetailSeen.has(dk)) { attrDetailSeen.add(dk); attributeDetails.push(["form", "action", rawAction]); }
      if (!attrSeen.has(rawAction)) { attrSeen.add(rawAction); attributes.push(rawAction); }
    }
    if (resolvedAction && resolvedAction !== rawAction && resolvedAction.length <= 500) {
      const dk = "form\u0000action\u0000" + resolvedAction;
      if (!attrDetailSeen.has(dk)) { attrDetailSeen.add(dk); attributeDetails.push(["form", "action", resolvedAction]); }
      if (!attrSeen.has(resolvedAction)) { attrSeen.add(resolvedAction); attributes.push(resolvedAction); }
    }
    forms.push({action: rawAction || resolvedAction, resolved_action: resolvedAction, method, inputs: formInputs.slice(0, 12)});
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
  const anyWidget = (selector) => Array.from(document.querySelectorAll(selector)).some((el) => {
    if (el.hidden || el.getAttribute("aria-hidden") === "true") return false;
    if ((el.getAttribute("data-size") || "").toLowerCase() === "invisible") return false;
    const cs = getComputedStyle(el);
    if (cs.display === "none" || cs.visibility === "hidden" || parseFloat(cs.opacity || "1") === 0) return false;
    return true;
  });
  const challengeMarkers = [];
  if (anyWidget(".cf-turnstile, [class*='cf-turnstile'], [id*='cf-turnstile'], [class*='cf-challenge'], [id*='cf-challenge'], iframe[src*='challenges.cloudflare.com']")) challengeMarkers.push("turnstile");
  if (anyWidget(".g-recaptcha, [class*='g-recaptcha'], iframe[src*='recaptcha/api2/bframe'], iframe[src*='recaptcha/enterprise/bframe']")) challengeMarkers.push("recaptcha");
  if (anyWidget(".h-captcha, [class*='h-captcha'], iframe[src*='hcaptcha']")) challengeMarkers.push("hcaptcha");
  if (anyWidget("altcha-widget, [class*='altcha'], iframe[src*='altcha']")) challengeMarkers.push("altcha");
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
    forms,
    row_texts: rowTexts,
    block_texts: blockTexts,
    results_text: resultsText,
    challenge_markers: challengeMarkers,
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
    r"^\s*(just a moment|attention required!|security check|verify you are human|client challenge|"
    r"human verification|checking your browser|robot check|are you a robot)\b", re.I)
_CHALLENGE_TITLE_WORD_RE = re.compile(r"\b(?:cloudflare|captcha|turnstile|recaptcha|hcaptcha|altcha)\b", re.I)
_INFO_TITLE_RE = re.compile(
    r"\b(?:faq|docs?|documentation|guide|help|about|blog|wiki|tutorial|overview|notes?|integration|how\s+to)\b",
    re.I,
)
_CHALLENGE_TECHNICAL_RE = re.compile(
    r"cf-(?:chl|challenge|ray|browser-verification|turnstile)|challenge-platform|challenges\.cloudflare\.com|"
    r"g-recaptcha|grecaptcha|h-captcha|altcha-widget", re.I)
_CHALLENGE_TEXT_RE = re.compile(
    r"verify you are human|verify your humanity|prove you are human|i(?:'|’)m not a robot|i am not a robot|"
    r"are you a robot|human verification|checking your browser|complete the security check|security check to continue",
    re.I)


def _status_int(value):
    try:
        status = int(value)
    except (TypeError, ValueError):
        return None
    return status if 100 <= status <= 599 else None


def external_block_from_documents(documents, title="", text="", final_document=None, dom_markers=None):
    """Deterministic external-block observation from the FINAL browser main-frame document response.

    ``documents`` remains the bounded diagnostic history, but an intermediate 403/503 that the script navigated
    past is not the run's final outcome.  Classification therefore inspects ``final_document`` (falling back to
    the last history row for older callers).  Bot-challenge detection requires interstitial evidence: a canonical
    title, or a sparse human-verification page with a technical marker/challenge title. Arbitrary article prose
    merely mentioning those words never qualifies.
    """
    rows = [row for row in (documents or []) if isinstance(row, dict)]
    last = final_document if isinstance(final_document, dict) else (rows[-1] if rows else None)
    if last is None:
        return None
    status = _status_int(last.get("status"))
    url = str(last.get("url") or "")
    clean_title = " ".join(str(title or "").split())
    clean_text = " ".join(str(text or "").split())[:20000]
    canonical_title = bool(_CHALLENGE_TITLE_RE.search(clean_title))
    dom_marker = bool(dom_markers)
    technical_marker = dom_marker or bool(_CHALLENGE_TECHNICAL_RE.search(clean_text))
    captcha_title = bool(_CHALLENGE_TITLE_WORD_RE.search(clean_title)) and not bool(_INFO_TITLE_RE.search(clean_title))
    human_text = bool(_CHALLENGE_TEXT_RE.search(clean_text))
    sparse = len(clean_text) <= 2500
    empty_shell = len(clean_text) == 0
    bot_challenge = (
        (canonical_title and (sparse or technical_marker or human_text))
        or (sparse and human_text and (technical_marker or status in EXTERNAL_BLOCK_STATUSES))
        or (sparse and technical_marker and (
            captcha_title or human_text or status in EXTERNAL_BLOCK_STATUSES
            or (dom_marker and empty_shell)
        ))
    )
    if status is not None and bot_challenge:
        return {"source": "browser_main_frame", "kind": "bot_challenge", "status": status, "url": url,
                "title": clean_title[:160],
                "reason": "browser main-frame navigation ended on a canonical bot-challenge interstitial"}
    if status in EXTERNAL_BLOCK_STATUSES:
        return {"source": "browser_main_frame", "kind": "http_status", "status": status, "url": url,
                "reason": f"browser main-frame navigation received HTTP {status}"}
    if status is not None and 500 <= status <= 599:
        return {"source": "browser_main_frame", "kind": "server_error", "status": status, "url": url,
                "reason": f"browser main-frame navigation received HTTP {status}"}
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


def _allowed_host(env=None):
    source = __import__("os").environ if env is None else env
    host = str(source.get("ATLAS_ALLOWED_HOST") or "").strip()
    if host:
        return host
    try:
        params = json.loads(source.get("ATLAS_PARAMS") or "{}")
    except Exception:
        return ""
    return str(params.get("__atlas_allowed_host") or "").strip() if isinstance(params, dict) else ""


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


def _fold_answer_text(value) -> str:
    return " ".join(str(value or "").split()).casefold()


def _answer_batch_values(answer, final_text, limit=600, max_total_chars=60000, max_needle_chars=1000):
    """Unique scalar/dict/record answer values absent from the visible final_text head, capped for IPC cost."""
    head = _fold_answer_text(final_text)
    out, seen = [], set()
    total_chars = 0

    def add(value):
        nonlocal total_chars
        if len(out) >= limit or total_chars >= max_total_chars or isinstance(value, bool) or value is None:
            return
        if not isinstance(value, (str, int, float)):
            return
        text = str(value).strip()
        if not text or len(text) > max_needle_chars:
            return
        marker = _fold_answer_text(text)
        if not marker or marker in seen or marker in head:
            return
        if total_chars + len(text) > max_total_chars:
            return
        seen.add(marker)
        out.append(text)
        total_chars += len(text)

    def walk(value):
        if len(out) >= limit or total_chars >= max_total_chars:
            return
        if isinstance(value, dict):
            for child in value.values():
                walk(child)
        elif isinstance(value, (list, tuple)):
            for child in value:
                walk(child)
        else:
            add(value)

    walk(answer)
    return out


def _large_document_needs_answer_batch(data, body) -> bool:
    def length(key):
        try:
            return int(data.get(key) or 0) if isinstance(data, dict) else 0
        except (TypeError, ValueError):
            return 0

    return (length("text_length") > 200000 or length("all_text_length") > 200000
            or len(body or "") >= 200000)


def _batched_answer_around_text(page, answer, final_text, data, body) -> str:
    """One bounded batch capture of long-page answer provenance; empty when the page is small or nothing is missing."""
    if not _large_document_needs_answer_batch(data, body):
        return ""
    needles = _answer_batch_values(answer, final_text)
    if not needles:
        return ""
    try:
        result = page.evaluate(ANSWER_AROUND_BATCH_JS, needles)
    except Exception:  # noqa: BLE001 - provenance capture is optional and must never break the run
        return ""
    rows = result.get("snippets") if isinstance(result, dict) else result
    if not isinstance(rows, (list, tuple)):
        return ""
    snippets = []
    for row in rows:
        text = row.get("text") if isinstance(row, dict) else row
        if isinstance(text, str) and text and text not in snippets:
            snippets.append(text)
    return "\n...\n".join(snippets)[:250000]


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


def _url_on_allowed_host(url, env=None):
    p = urllib.parse.urlsplit(str(url or ""))
    if p.scheme not in ("http", "https") or not p.netloc:
        return False
    allowed = _allowed_host(env)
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
_PASSIVE_INFRA_BEACON_PAYLOAD_MAX_CHARS = 65536
_PASSIVE_INFRA_BEACON_RESOURCE_TYPES = frozenset({"fetch", "xhr", "beacon", "ping", "other"})
_PASSIVE_INFRA_BEACON_PATH_RX = re.compile(
    r"(?i)^(?:"
    r"/cdn-cgi/(?:challenge-platform/|bm/cv/)"
    r"|/cdn-cgi/rum(?:/|$)"
    r"|/cdn-cgi/trace(?:/|$)"
    r"|/_sec/cp_challenge/"
    r"|/akam/"
    r"|/_vercel/(?:insights|speed-insights)/"
    r"|/csp-report(?:/|$)"
    r"|/report-uri(?:/|$)"
    r")"
)
# A positively matched infrastructure path is still not passive when its own route shape looks like an application
# mutation. These words keep the exemption narrow; ordinary commit/session vocabulary is checked separately.
_PASSIVE_INFRA_BEACON_DENY_RX = re.compile(
    r"(?i)(?:^|[/?&._=-])(?:api|submit|login|sign[-_]?in|form|mutation|graphql)(?:[/?&._=-]|$)"
)
_PASSIVE_INFRA_COOKIE_NAMES = frozenset({
    "__cf_bm", "cf_clearance", "_cfuvid", "_abck", "bm_sz", "ak_bmsc", "aws-waf-token",
})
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


_PASSIVE_INFRA_BEACON_BODY_DENY_RX = re.compile(
    r"(?i)\b(?:checkout|check[-_]?out|orders?|purchase|payments?|pay|confirm|confirmation)\b"
)
_PASSIVE_INFRA_BEACON_FORM_KEY_RX = re.compile(
    r"(?i)(?:^|[&\s])(?:pass(?:word)?|passwd|credential|secret|cc(?:ard)?|card(?:number)?|cvv|cvc|"
    r"sku|cart|basket|order|checkout|payment|comment|message|email|username|user(?:name)?|quantity|price)\s*="
)
_PASSIVE_INFRA_BEACON_CONTENT_TYPES = (
    "",
    "application/json",
    "text/plain",
    "application/csp-report",
    "application/reports+json",
    "application/octet-stream",
)


def _json_keys_clean_for_beacon(value, *, max_depth: int = 8, max_nodes: int = 2000) -> bool:
    stack = [(value, 0)]
    seen = 0
    while stack:
        cur, depth = stack.pop()
        if depth > max_depth:
            return False
        seen += 1
        if seen > max_nodes:
            return False  # fail closed if payload exceeds bounded inspection budget
        if isinstance(cur, dict):
            for key, child in cur.items():
                if _ANALYTICS_PAYLOAD_FORBIDDEN_RX.search(str(key)):
                    return False
                stack.append((child, depth + 1))
        elif isinstance(cur, list):
            for child in cur:
                stack.append((child, depth + 1))
    return True


def _passive_infra_beacon_payload_ok(body: str, content_type: str) -> bool:
    if body == "\0" or len(body or "") > _PASSIVE_INFRA_BEACON_PAYLOAD_MAX_CHARS:
        return False
    base_ctype = str(content_type or "").split(";", 1)[0].strip().casefold()
    if base_ctype not in _PASSIVE_INFRA_BEACON_CONTENT_TYPES and not base_ctype.endswith("+json"):
        return False
    text = (body or "").strip()
    if not text:
        return True
    if _PASSIVE_INFRA_BEACON_BODY_DENY_RX.search(text):
        return False
    if base_ctype in ("application/json", "application/csp-report", "application/reports+json") or base_ctype.endswith("+json"):
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError):
            return False
        return isinstance(parsed, (dict, list)) and _json_keys_clean_for_beacon(parsed)
    if _PASSIVE_INFRA_BEACON_FORM_KEY_RX.search(text):
        return False
    return True


def _passive_infra_beacon(request, env, method: str, url: str, path: str, body: str,
                          carries_slot: bool, resource_type: str, content_type: str = "") -> bool:
    """Whether a same-host POST is a positively identified passive CDN/WAF/RUM/CSP endpoint.

    The exemption requires POST, a configured same-host origin, a matching passive infrastructure
    endpoint, subresource transport, a bounded telemetry-shaped payload, no task slot values, and
    no commit/session vocabulary.
    """
    if str(method or "").upper() != "POST":
        return False
    if not _allowed_host(env) or not _url_on_allowed_host(url, env):
        return False
    if carries_slot or not _PASSIVE_INFRA_BEACON_PATH_RX.search(path or ""):
        return False
    if not _passive_infra_beacon_payload_ok(body, content_type):
        return False  # an unreadable/unknown, oversized, or non-telemetry body cannot be proven passive
    if resource_type not in _PASSIVE_INFRA_BEACON_RESOURCE_TYPES:
        return False
    if _main_frame_document_navigation(request):
        return False
    if _SESSION_OPERATION_RX.search(path or "") or _PASSIVE_INFRA_BEACON_DENY_RX.search(path or ""):
        return False
    return True


def _write_relevant_cookie_names(changed_entries, effect: str, slot_values=()):
    """Cookie mutations relevant to effect auditing; passive bot-manager cookies are noise only on reads
    when their value does not carry any task slot value."""
    kept, _slot_hits = _write_relevant_cookie_audit(changed_entries, effect, slot_values)
    return kept


def _write_relevant_cookie_audit(changed_entries, effect: str, slot_values=()):
    is_read_only = str(effect or "").strip().casefold() == "read_only"
    slots = [str(v).casefold() for v in (slot_values or ()) if str(v).strip()]
    kept = []
    slot_hits = []
    for item in changed_entries or ():
        if isinstance(item, tuple) and len(item) >= 2:
            name, new_val = str(item[0]), str(item[1] or "")
        else:
            name, new_val = str(item), ""
        folded = urllib.parse.unquote_plus(new_val).casefold()
        has_slot = bool(slots and any(slot in folded for slot in slots))
        if is_read_only and name in _PASSIVE_INFRA_COOKIE_NAMES and not has_slot:
            continue
        if name not in kept:
            kept.append(name)
        if has_slot and name not in slot_hits:
            slot_hits.append(name)
    return kept, slot_hits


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


def _bot_sensor_payload(body):
    """A JSON object whose only key is `sensor_data` (bot-manager fingerprint beacon), nothing else."""
    text = str(body or "").strip()
    if not text.startswith("{") or len(text) > 64 * 1024:
        return False
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return False
    return isinstance(data, dict) and set(data) == {"sensor_data"} and isinstance(data["sensor_data"], str)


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
    path = target.path or "/"
    pathish = path + (("?" + target.query) if target.query else "")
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
    if _PASSIVE_INFRA_BEACON_PATH_RX.search(path or ""):
        if _passive_infra_beacon(request, env, method, url, path, body, carries_slot, resource_type, content_type):
            return "telemetry"
        return "external_write"  # rejected infra-path requests never fall through to generic beacon rules
    beacon_transport = method == "POST" and resource_type in {"ping", "beacon"}
    if method == "POST" and resource_type in {"xhr", "fetch"} and _bot_sensor_payload(body):
        return "telemetry"  # Akamai Bot Manager sensor beacon (openjdk.org, 8 Dec): page-driven, carries no task data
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


def bind_record(page=None, selector=None, record_key=None, bindings=None):
    """Record explicit leaf record identity with the active run's collector.

    A caller may pass the live Playwright ``page`` for a fresh runtime-owned selector check.  Without it,
    only a selector already proven by this run's trusted read_field/read_list/read_kv helpers is eligible;
    script-declared values alone are never promoted into record identity.
    """
    if isinstance(page, str) and selector is None:  # backwards-compatible bind_record("#selector")
        page, selector = None, page
    recorder = getattr(_RECORD_OBS, "bind_record", None)
    if not callable(recorder):
        raise RuntimeError("RECORD_IDENTITY_RUNTIME_INACTIVE")
    return recorder(page=page, selector=selector, record_key=record_key, bindings=bindings)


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


def launch_chromium(pw, **kwargs):
    """Headless Chromium on the full build (new headless) by default: some sites 403 the headless shell
    (openjdk.org, 8 Dec). ATLAS_BROWSER_CHANNEL='' keeps the shell; a missing full build falls back to it."""
    channel = __import__("os").environ.get("ATLAS_BROWSER_CHANNEL", "chromium").strip()
    kwargs.setdefault("headless", True)
    if channel and "channel" not in kwargs:
        try:
            return pw.chromium.launch(channel=channel, **kwargs)
        except Exception:  # noqa: BLE001 - full build not installed: the headless shell still works
            pass
    return pw.chromium.launch(**kwargs)


def main(run):
    from playwright.sync_api import sync_playwright
    t0 = time.perf_counter()
    with sync_playwright() as pw:
        browser = launch_chromium(pw)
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
    if (str(env.get("ATLAS_EFFECT_CLASS") or "").strip().casefold() == "external_commit"
            and env.get("ATLAS_COMMIT_APPROVED") != "1"):
        out["error"] = "COMMIT_BLOCKED: external_commit requires explicit approval"
        out["session_alive"] = bool(persistent and keep_open and page is not None and not page.is_closed())
        return out
    if persistent:
        ctx = session_ctx
    else:
        ss = env.get("ATLAS_STORAGE_STATE")  # signed-in runs: cookies from a temp file
        ctx = browser.new_context(user_agent=UA, **({"storage_state": ss} if ss else {}))
    blocked = []
    form_nav_events = []
    nav_listener = req_listener = network_listener = response_listener = None
    snapshot_listeners = []
    try:
        ctx._atlas_block_media = env.get("ATLAS_BLOCK_MEDIA", "1") == "1"
        if ctx._atlas_block_media and not getattr(ctx, "_atlas_media_route_installed", False):
            media_context_ref = __import__("weakref").ref(ctx)

            def _media(route):
                context = media_context_ref()
                block = getattr(context, "_atlas_block_media", True) if context is not None else True
                if block and route.request.resource_type in BLOCK_TYPES:
                    return route.abort()
                return route.fallback()
            ctx.route("**/*", _media)  # on: replay_bench 20 Nov, 74/74 same answers
            ctx._atlas_media_route_installed = True
        sim = [tuple(x.split("=", 1)) for x in env.get("ATLAS_SIMULATE", "").split(";") if "=" in x]
        ctx._atlas_simulate = sim
        if sim and not getattr(ctx, "_atlas_simulate_route_installed", False):
            sim_context_ref = __import__("weakref").ref(ctx)

            def _h(route):
                # simulated redesign (demo only): rename class/id tokens in HTML documents
                context = sim_context_ref()
                sim_now = getattr(context, "_atlas_simulate", []) if context is not None else []
                if not sim_now or route.request.resource_type != "document":
                    return route.fallback()
                resp = route.fetch()
                body = resp.text()
                for a, b in sim_now:
                    body = re.sub(r"(?<=[\s\"'.#-])" + re.escape(a) + r"(?=[\s\"'])", b, body)
                route.fulfill(response=resp, body=body)
            ctx.route("**/*", _h)
            ctx._atlas_simulate_route_installed = True
        write_allowance = _external_write_allowance(env)
        write_budget = {"count": 0, "over": False, "limit": write_allowance}
        if write_allowance is not None:
            if not getattr(ctx, "_atlas_write_budget_route_installed", False):
                write_context_ref = __import__("weakref").ref(ctx)

                def _write_budget(route):
                    context = write_context_ref()
                    sink = getattr(context, "_atlas_write_budget_sink", None) if context is not None else None
                    request = route.request
                    method = str(getattr(request, "method", "GET") or "GET").upper()
                    write = method not in ("GET", "HEAD", "OPTIONS")
                    url = str(getattr(request, "url", "") or "")
                    same_site = _url_on_allowed_host(url)
                    # Without an allowed host every non-GET HTTP(S) write is treated conservatively as in scope.
                    if not same_site and not _allowed_host():
                        same_site = urllib.parse.urlsplit(url).scheme in ("http", "https")
                    if not write or not same_site or sink is None:
                        return route.fallback()
                    guard_env = getattr(context, "_atlas_write_budget_env", env) if context is not None else env
                    write_class = _write_request_class(request, guard_env, form_events=getattr(context, "_atlas_form_nav_sink", None))
                    sink.setdefault("classes", []).append(write_class)
                    if write_class in ("telemetry", "session_operation", "form_navigation"):
                        return route.fallback()  # passive telemetry and reversible session state are not external commits
                    if sink["count"] >= int(sink.get("limit") or 0):
                        sink["over"] = True
                        return route.abort()
                    sink["count"] += 1
                    return route.fallback()
                ctx.route("**/*", _write_budget)
                ctx._atlas_write_budget_route_installed = True
            ctx._atlas_write_budget_sink = write_budget
            ctx._atlas_write_budget_env = env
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
                    return route.abort()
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
        if not getattr(ctx, "_atlas_dom_helpers_installed", False):
            ctx.add_init_script(ATLAS_DOM_API_JS + ";")
            ctx._atlas_dom_helpers_installed = True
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
        if page is None:
            page = ctx.new_page()
        visit = {"value": 0}  # main-frame navigation count: occurrence budgets are per page visit
        visited_urls = []
        visited_seen = set()
        visited_host_samples = {}

        def _nav_url(value):
            try:
                url = urllib.parse.urldefrag(str(value or ""))[0]
                parts = urllib.parse.urlsplit(url)
            except Exception:  # noqa: BLE001 - provenance capture must never break the run
                return ""
            return url if parts.scheme in ("http", "https") and parts.netloc else ""

        def _remember_host_sample(url):
            try:
                parts = urllib.parse.urlsplit(url)
                scheme = (parts.scheme or "").casefold()
                host = (parts.hostname or "").casefold()
                port = parts.port or (443 if scheme == "https" else 80 if scheme == "http" else None)
                origin_key = (scheme, host, port) if (scheme and host) else None
            except Exception:  # noqa: BLE001
                origin_key = None
            if origin_key and origin_key not in visited_host_samples:
                visited_host_samples[origin_key] = url

        def _remember_url(value):
            url = _nav_url(value)
            if not url:
                return
            _remember_host_sample(url)
            if url in visited_seen or len(visited_urls) >= 50:
                return
            visited_seen.add(url)
            visited_urls.append(url)

        def _finish_visited_urls():
            final = _nav_url(page.url)
            if final:
                _remember_host_sample(final)
            if final and final not in visited_seen:
                if len(visited_urls) >= 50:
                    visited_seen.discard(visited_urls.pop())
                visited_seen.add(final)
                visited_urls.append(final)
            out["visited_urls"] = list(visited_urls)
            if visited_host_samples:
                out["visited_host_urls"] = list(visited_host_samples.values())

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

        def _redirected_from_request(request):
            try:
                upstream = getattr(request, "redirected_from", None)
                if callable(upstream):
                    upstream = upstream()
            except Exception:  # noqa: BLE001 - provenance capture must never break the run
                return None
            return upstream

        def _response_redirect_chain(request, terminal_url):
            """Ordered http(s) document redirect chain ending at this response URL, bounded against cycles."""
            chain = []
            seen = set()
            upstream = _redirected_from_request(request)
            while upstream is not None and len(chain) < 32:
                url = _nav_url(getattr(upstream, "url", ""))
                if not url or url in seen:
                    break
                seen.add(url)
                chain.append(url)
                upstream = _redirected_from_request(upstream)
            chain.reverse()
            terminal = _nav_url(terminal_url)
            if terminal and (not chain or chain[-1] != terminal):
                chain.append(terminal)
            return chain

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
                chain = _response_redirect_chain(request, row["url"])
                if len(chain) > 1:
                    row["redirect_chain"] = chain
                    row["redirect_from"] = chain[-2]
                # Sample every observed document-response origin BEFORE the 50-row diagnostic cap.
                _remember_host_sample(row["url"])
                for hop in chain:
                    _remember_host_sample(hop)
                try:
                    headers = getattr(response, "headers", None)
                    loc = headers.get("location") if isinstance(headers, dict) else None
                    if isinstance(loc, str) and loc.strip():
                        _remember_host_sample(urllib.parse.urljoin(row["url"], loc.strip()))
                except Exception:  # noqa: BLE001
                    pass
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
        record_observations = []
        trusted_dom_reads = {}

        def _ws(value, cap=0):
            text = " ".join(str(value or "").split())
            return text[:cap] if cap else text

        def _observe_selector(raw_selector, use_cache=True):
            """Live Playwright proof that a selector matches, plus a bounded trusted excerpt."""
            del use_cache  # always query the live DOM so reloads/in-place updates never reuse stale proofs
            selector = _ws(raw_selector)
            if not selector or len(selector) > 500:
                return None
            key = selector
            js = """(sel) => { let e = null; try { e = document.querySelector(sel); } catch (x) { return null; }
                if (!e) return null; const attrs = [];
                for (const a of Array.from(e.attributes || [])) if (a.name === 'id' || a.name.startsWith('data-')) attrs.push(String(a.value));
                const t = (((e.innerText || e.textContent || '') + ' ' + (e.value || '') + ' ' + attrs.join(' ')).replace(/\\s+/g, ' ')).trim();
                return t.slice(0, 4000); }"""
            try:
                with _effect_suspended():
                    text = page.evaluate(js, selector)
                    url = str(page.url or "")
            except Exception:  # noqa: BLE001
                return None
            if not isinstance(text, str):
                return None
            proof = {"url": url, "selector": key[:240], "matched_text_excerpt": _ws(text, 500), "_text": _ws(text, 4000)}
            if len(trusted_dom_reads) < 100:
                trusted_dom_reads[key] = proof
            return proof

        def _public_proof(proof):
            return {"url": proof.get("url") or "", "selector": proof.get("selector") or "",
                    "matched_text_excerpt": proof.get("matched_text_excerpt") or ""}

        def _append_identity(selector=None, record_key=None, bindings=None, proofs=None):
            obs = {}
            if selector:
                obs["selector"] = str(selector)[:240]
            if record_key:
                obs["record_key"] = _ws(record_key, 240)
            rows = []
            for row in bindings if isinstance(bindings, (list, tuple)) else []:
                clean = _clean_record_binding(row)
                if clean is not None and clean not in rows:
                    rows.append(clean)
            if rows:
                obs["bindings"] = rows[:100]
            if proofs:
                obs["proofs"] = [_public_proof(x) for x in proofs if x]
            if not obs:
                return None
            record_observations.append(obs)
            return len(record_observations) - 1

        def _finish_record_identity():
            selector = record_key = ""
            bindings, proofs, seen, seen_proofs = [], [], set(), set()
            final = str(page.url or "")
            final_canonical = _canonical_record_url(final)
            final_live_proofs = {}

            def _live_final_proof(sel: str):
                if not sel:
                    return None
                if sel not in final_live_proofs:
                    final_live_proofs[sel] = _observe_selector(sel, use_cache=False)
                return final_live_proofs[sel]

            for obs in record_observations:
                raw_final_proofs = [proof for proof in (obs.get("proofs") or [])
                                    if final_canonical and proof.get("url")
                                    and _canonical_record_url(proof.get("url")) == final_canonical]
                if not raw_final_proofs:
                    continue
                live_matches = []
                for proof in raw_final_proofs:
                    live = _live_final_proof(str(proof.get("selector") or ""))
                    if (live is None or not live.get("url")
                            or _canonical_record_url(live.get("url")) != final_canonical):
                        continue
                    if live.get("matched_text_excerpt") != proof.get("matched_text_excerpt"):
                        continue
                    live_matches.append((proof, live))
                if not live_matches:
                    continue
                live_proof_objs = [live for _proof, live in live_matches]
                if not selector and obs.get("selector"):
                    selector = obs["selector"]
                obs_key = obs.get("record_key")
                if not record_key and obs_key and any(_value_in_proof(obs_key, live) for live in live_proof_objs):
                    record_key = obs_key
                for row in obs.get("bindings") or []:
                    kind = str(row.get("kind") or "")
                    if kind in {"url_path", "url_query", "hash_route"}:
                        if not _url_binding_observed(row):
                            continue
                    elif not any(_value_in_proof(row.get("value"), live) for live in live_proof_objs):
                        continue
                    key = (row.get("param"), json.dumps(row.get("value"), sort_keys=True, ensure_ascii=False),
                           row.get("kind"), row.get("locator"))
                    if key not in seen:
                        seen.add(key)
                        bindings.append(row)
                for proof, _live in live_matches:
                    key = (proof.get("url"), proof.get("selector"), proof.get("matched_text_excerpt"))
                    if key not in seen_proofs:
                        seen_proofs.add(key)
                        proofs.append(dict(proof))
            if not (selector or record_key or bindings):
                return None
            out_identity = {"schema": "atlas.record_identity/v1", "source_url": final,
                            "canonical_url": _canonical_record_url(final), "bindings": bindings[:100]}
            if selector:
                out_identity["selector"] = selector
            if record_key:
                out_identity["record_key"] = record_key
            if proofs:
                out_identity["observations"] = proofs[:100]
            return json.loads(json.dumps(out_identity, ensure_ascii=False))

        def _slot_values():
            try:
                values = json.loads(env.get("ATLAS_PARAMS") or "{}")
            except (TypeError, ValueError):
                return {}
            return values if isinstance(values, dict) else {}

        def _same_value(a, b):
            return _ws(a).casefold() == _ws(b).casefold()

        def _value_in_proof(value, proof):
            needle = _ws(value).casefold()
            return bool(needle and proof and needle in str(proof.get("_text") or "").casefold())

        def _url_binding_observed(row):
            try:
                parts = urllib.parse.urlsplit(str(page.url or ""))
            except (TypeError, ValueError):
                return False
            value, locator, kind = row.get("value"), str(row.get("locator") or ""), row.get("kind")
            def exact(a, b):
                return _ws(a) == _ws(b)

            if kind == "url_path":
                return any(exact(seg, value) and exact(seg, locator) for seg in
                           [urllib.parse.unquote(x) for x in parts.path.split("/") if x])
            if kind == "url_query":
                return any(k == locator and exact(v, value) for k, v in
                           urllib.parse.parse_qsl(parts.query, keep_blank_values=True))
            if kind != "hash_route" or not parts.fragment.startswith(("/", "!/")):
                return False
            route = parts.fragment[1:] if parts.fragment.startswith("!") else parts.fragment
            route_path, _, route_query = route.partition("?")
            return (any(exact(seg, value) and exact(seg, locator) for seg in
                        [urllib.parse.unquote(x) for x in route_path.split("/") if x])
                    or any(k == locator and exact(v, value) for k, v in
                           urllib.parse.parse_qsl(route_query, keep_blank_values=True)))

        def _binding_verified(row, selector, proof):
            param, value, kind = str(row.get("param") or ""), row.get("value"), str(row.get("kind") or "")
            slots = _slot_values()
            if param not in slots or not _same_value(slots.get(param), value):
                return False
            if kind in {"url_path", "url_query", "hash_route"}:
                return _url_binding_observed(row)
            if kind == "dom_selector":
                return _value_in_proof(value, proof)
            if kind in {"record_field", "heading"}:
                return _value_in_proof(value, proof)
            return False

        runtime_page = page

        def _bind_record_impl(page=None, selector=None, record_key=None, bindings=None):
            if isinstance(page, str) and selector is None:
                page, selector = None, page
            if page is not None and page is not runtime_page:
                return None
            selector_text = _ws(selector)
            if not selector_text:
                return None
            proof = _observe_selector(selector_text, use_cache=False)
            if proof is None or not proof.get("url") or _canonical_record_url(proof.get("url")) != _canonical_record_url(runtime_page.url):
                return None
            rows = []
            for row in bindings if isinstance(bindings, (list, tuple)) else []:
                clean = _clean_record_binding(row)
                if clean is not None and _binding_verified(clean, selector_text, proof) and clean not in rows:
                    rows.append(clean)
            key = _ws(record_key, 240) if record_key is not None and _value_in_proof(record_key, proof) else ""
            return _append_identity(selector=_record_selector_locator(selector_text) or selector_text[:240],
                                    record_key=key, bindings=rows, proofs=[proof])

        def _record_dom_selector(raw_selector, locator):
            raw_proof = _observe_selector(raw_selector)
            locator_proof = raw_proof if locator == raw_selector else _observe_selector(locator)
            proofs = []
            for proof in (raw_proof, locator_proof):
                if proof is not None and _ws(proof.get("_text")) and proof not in proofs:
                    proofs.append(proof)
            if not proofs:
                return None
            bindings = []
            for key, value in _slot_values().items():
                if str(key).startswith("__") or isinstance(value, (dict, list, tuple, set)):
                    continue
                if any(_value_in_proof(value, proof) for proof in proofs):
                    row = _clean_record_binding({"param": key, "value": value, "kind": "dom_selector",
                                                 "locator": locator})
                    if row is not None:
                        bindings.append(row)
            return _append_identity(selector=locator, bindings=bindings, proofs=proofs)

        missing_record_state = object()
        old_bind_record = getattr(_RECORD_OBS, "bind_record", missing_record_state)
        old_dom_selector = getattr(_RECORD_OBS, "dom_selector", missing_record_state)
        _RECORD_OBS.bind_record = _bind_record_impl
        _RECORD_OBS.dom_selector = _record_dom_selector
        # Model-written clicks/fills/waits default to Playwright's 30 s; a missing element then holds the whole
        # shot for 30 s before the repair can start. Navigation keeps 30 s (slow sites load, they don't vanish).
        act_ms = int(env.get("ATLAS_ACTION_TIMEOUT_MS", "10000") or 0)
        if act_ms > 0:
            page.set_default_timeout(act_ms)
            page.set_default_navigation_timeout(15000)
        # [method, url, main-frame navigation, sends a slot value]: read-only evidence for HTTP replay (compiled.py)
        reqs = out["requests"] = []
        vals = _write_slot_values(env)

        def _req(r):
            try:
                nav = r.is_navigation_request() and r.frame.parent_frame is None
                write = r.method not in ("GET", "HEAD", "OPTIONS")
                if tracker_guard_active and write and _url_is_third_party_tracker(r.url, tracker_site):
                    return
                if (nav or write) and len(reqs) >= 300:
                    out["requests_truncated"] = True  # the audit is incomplete; downstream treats it as unverifiable
                elif nav or write:
                    try:
                        body = (r.post_data or "") if write else ""
                    except Exception:  # noqa: BLE001 - binary body: count it as sending the value
                        body = "\0".join(vals)
                    sent = urllib.parse.unquote_plus(r.url + " " + body).casefold() if write else ""
                    carries_slot = any(v in sent for v in vals)
                    if write:
                        write_class = _write_request_class(r, env, form_events=form_nav_events)
                        if write_class in ("telemetry", "form_navigation"):
                            reqs.append({"method": r.method, "url": r.url, "navigation": nav,
                                         "sends_slot": carries_slot, "kind": write_class})
                            return
                    reqs.append([r.method, r.url, nav, carries_slot])
            except Exception:  # noqa: BLE001
                pass
        ctx.on("request", _req)
        req_listener = _req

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
        old_capture = getattr(_EFFECT, "snapshot_capture", missing)
        _EFFECT.snapshot_capture = lambda: _capture_page_snapshot()
        try:
            out["answer"] = run(page)
        except Exception as e:  # noqa: BLE001
            out["error"] = f"{type(e).__name__}: {str(e)[:400]}"
        finally:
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
            if old_bind_record is missing_record_state:
                with __import__("contextlib").suppress(Exception):
                    delattr(_RECORD_OBS, "bind_record")
            else:
                _RECORD_OBS.bind_record = old_bind_record
            if old_dom_selector is missing_record_state:
                with __import__("contextlib").suppress(Exception):
                    delattr(_RECORD_OBS, "dom_selector")
            else:
                _RECORD_OBS.dom_selector = old_dom_selector

            effect = str(env.get("ATLAS_EFFECT_CLASS") or "").strip().casefold()
            mutations = []
            after_cookies = None
            try:
                after_cookies = _cookie_snapshot()
            except Exception:  # noqa: BLE001
                pass
            if before_cookies is not None and after_cookies is not None:
                changed_entries = sorted(
                    ((key[0], after_cookies.get(key)) for key in set(before_cookies) | set(after_cookies)
                     if before_cookies.get(key) != after_cookies.get(key)),
                    key=lambda item: item[0],
                )
                changed_names, slot_cookie_names = _write_relevant_cookie_audit(
                    changed_entries, effect, _write_slot_values(env))
                if changed_names:
                    cookie_mut = {"kind": "cookie_change", "names": changed_names}
                    if slot_cookie_names:
                        cookie_mut["carries_slot"] = True
                        cookie_mut["slot_names"] = slot_cookie_names
                    mutations.append(cookie_mut)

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
        direct_download_urls = []
        last_direct_url = ""
        for row in (locals().get("dls") or []):
            if not isinstance(row, dict) or not row.get("direct"):
                continue
            for value in (row.get("url"), row.get("final_url")):
                url = _nav_url(value)
                if url and url not in direct_download_urls:
                    direct_download_urls.append(url)
                    last_direct_url = url
        for url in direct_download_urls:
            _remember_url(url)
        _finish_visited_urls()
        browser_final = _nav_url(page.url)
        out["final_url"] = last_direct_url if last_direct_url and not browser_final else page.url
        record_identity = _finish_record_identity()
        if record_identity is not None:
            out["record_identity"] = record_identity
        challenge_markers = []
        try:
            # Same page read as the CU harness (headings first, then main||body innerText, 200,000 chars =
            # PAGE_TEXT_GRADE_CAP) so both arms are graded on identical text. Prompts cap it themselves
            # (scriptgen.observe_text).
            d = page.evaluate(PAGE_TEXT_JS)
            if isinstance(d, dict) and isinstance(d.get("challenge_markers"), list):
                challenge_markers = d["challenge_markers"]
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
            if d.get("forms"):
                out["final_forms"] = d["forms"]
            with __import__("contextlib").suppress(Exception):
                structure = page.evaluate(ATLAS_DOM_CALL_JS, ["outline", []])
                if isinstance(structure, dict):
                    out["final_structure"] = structure
            # Long pages: answer rows can sit past the 200,000-char read. Capture all missing scalar/dict/record
            # values in one JS round trip for Atlas's own grounding (full_text); small pages pay no extra IPC cost.
            ans = out.get("answer")
            around = _batched_answer_around_text(page, ans, out["final_text"], d, body)
            if around:
                out["full_text"] = around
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
            final_document=final_document_response["value"], dom_markers=challenge_markers)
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
        if nav_listener is not None:
            with __import__("contextlib").suppress(Exception):
                page.remove_listener("framenavigated", nav_listener)
        for event_name, listener in snapshot_listeners:
            with __import__("contextlib").suppress(Exception):
                page.remove_listener(event_name, listener)
        with __import__("contextlib").suppress(Exception):
            delattr(page, "_atlas_capture_snapshot")
        if req_listener is not None:
            with __import__("contextlib").suppress(Exception):
                ctx.remove_listener("request", req_listener)
        if response_listener is not None:
            with __import__("contextlib").suppress(Exception):
                page.remove_listener("response", response_listener)
        with __import__("contextlib").suppress(Exception):
            delattr(page, "_atlas_record_document_response")
        if network_listener is not None:
            with __import__("contextlib").suppress(Exception):
                page.remove_listener("requestfinished", network_listener)
        if getattr(ctx, "_atlas_blocked_sink", None) is blocked:
            ctx._atlas_blocked_sink = None
        if getattr(ctx, "_atlas_write_budget_sink", None) is write_budget:
            ctx._atlas_write_budget_sink = None
        if getattr(ctx, "_atlas_form_nav_sink", None) is form_nav_events:
            ctx._atlas_form_nav_sink = None
        if not persistent or not keep_open:
            ctx.close()
    out["session_alive"] = bool(persistent and keep_open and page is not None and not page.is_closed())
    return out
# --- end helpers ---
