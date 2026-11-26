# --- Atlas runtime helpers (inlined verbatim into generated scripts; no Atlas import needed) ---
import json
import re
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


CREDENTIAL_RE = re.compile(r"(?i)pass(word|wd|code)?\b|credential|secret")


def _element_meta(loc, selector=""):
    """Best-effort input metadata for runtime credential checks; empty when the element cannot be inspected."""
    try:
        d = loc.evaluate("""(e) => ({type: e.type || '', name: e.name || '', id: e.id || '',
                                    autocomplete: e.getAttribute('autocomplete') || ''})""")
    except Exception:
        d = {}
    return " ".join([str(selector), str(d.get("type") or ""), str(d.get("name") or ""),
                     str(d.get("id") or ""), str(d.get("autocomplete") or "")])


def _credential_allowed(value):
    """Only the user task text carried in the harness-owned channel may authorize a credential.
    ATLAS_PARAMS is model/shape data: flags in it (allow_credentials, _allow_*, _atlas_task) never count."""
    task = str(__import__("os").environ.get("ATLAS_TRUSTED_TASK") or "")
    return bool(str(value) and str(value) in task)


def _check_credential_entry(loc, selector, value, key=""):
    meta = _element_meta(loc, selector) + " " + str(key)
    if CREDENTIAL_RE.search(meta) and not _credential_allowed(value):
        raise RuntimeError("CREDENTIAL_REFUSED: password/secret field value was not explicitly provided by the user task")


check_credential_entry = _check_credential_entry


def search_form(page, input_selector, query):
    loc = page.locator(input_selector).first
    _check_credential_entry(loc, input_selector, query)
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


def fill_form(page, fields, values, submit_sel=None):
    """fields: {key: {selector, type, options?, label}}; values: {key: value}. Writes happen only here, at run time."""
    for key, val in values.items():
        f = fields.get(key)
        if not f:
            raise RuntimeError(f"FIELD_UNKNOWN: {key!r}; known {list(fields)[:20]}")
        sel, typ = f["selector"], f.get("type", "text")
        loc = page.locator(sel).first
        if typ not in ("select-one", "select", "checkbox", "radio"):
            _check_credential_entry(loc, sel, val, key=key)
        if typ == "select-one" or typ == "select":
            try:
                loc.select_option(label=str(val), timeout=5000)
            except Exception:
                loc.select_option(str(val), timeout=5000)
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


OBS_JS = r"""() => {
  const root = document.querySelector("main, [role=main], #content, article") || document.body;
  const vis = (e) => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  const all = [...document.querySelectorAll("a[href]")].filter(vis);
  const ordered = [...all.filter((a) => root.contains(a)), ...all.filter((a) => !root.contains(a))];
  const links = ordered.map((a) => [(a.innerText || "").replace(/\s+/g, " ").trim().slice(0, 80), a.href]).filter(([t]) => t);
  const ctl = [...document.querySelectorAll("button, [role=tab], [role=button], summary")].filter(vis)
    .map((b) => (b.innerText || b.getAttribute("aria-label") || "").replace(/\s+/g, " ").trim().slice(0, 60)).filter(Boolean);
  return {links: links.slice(0, 80), controls: [...new Set(ctl)].slice(0, 30)};
}"""


BLOCK_TYPES = {"image", "media", "font"}  # never needed to read a page; CSS stays (innerText depends on it)


def _params() -> dict:
    try:
        params = json.loads(__import__("os").environ.get("ATLAS_PARAMS") or "{}")
    except Exception:
        return {}
    return params if isinstance(params, dict) else {}


def _wants_params(run) -> bool:
    try:
        inspect = __import__("inspect")
        sig = inspect.signature(run)
    except (TypeError, ValueError):
        return False
    positional = [p for p in sig.parameters.values()
                  if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)]
    return len(positional) >= 2 or any(p.kind == inspect.Parameter.VAR_POSITIONAL
                                       for p in sig.parameters.values())


def _invoke_run(run, page):
    return run(page, _params()) if _wants_params(run) else run(page)


def _observe(page) -> dict:
    """Trusted final-page observation (links and controls), collected outside model-supplied code."""
    try:
        o = page.evaluate(OBS_JS)
    except Exception:
        return {}
    return o if isinstance(o, dict) else {}


def run_and_observe(browser, run):
    """Trusted runner boundary used by the warm worker and cold runner shim.

    The browser, final URL/text/title and observation are all owned here; only the small `run` callable
    comes from the generated script. Both legacy run(page) and shape-aware run(page, params) are accepted.
    """
    return run_in_browser(browser, run)


def run_cold(run):
    """Launch a browser for one saved script and return the trusted result dict (without printing it)."""
    from playwright.sync_api import sync_playwright
    t0 = time.perf_counter()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            out = run_and_observe(browser, run)
        finally:
            browser.close()
    out["run_s"] = round(time.perf_counter() - t0, 2)
    return out


def main(run):
    out = run_cold(run)
    token = __import__("os").environ.get("ATLAS_RESULT_TOKEN")
    print("ATLAS_RESULT " + ((token + " ") if token else "") + json.dumps(out))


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
        # Model-written clicks/fills/waits default to Playwright's 30 s; a missing element then holds the whole
        # shot for 30 s before the repair can start. Navigation keeps 30 s (slow sites load, they don't vanish).
        act_ms = int(env.get("ATLAS_ACTION_TIMEOUT_MS", "10000") or 0)
        if act_ms > 0:
            page.set_default_timeout(act_ms)
            page.set_default_navigation_timeout(30000)
        # [method, url, main-frame navigation, sends a slot value]: read-only evidence for HTTP replay (compiled.py)
        reqs = out["requests"] = []
        vals = [str(v).casefold() for v in _params().values() if str(v).strip()]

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
        try:
            out["answer"] = _invoke_run(run, page)
        except Exception as e:  # noqa: BLE001
            out["error"] = f"{type(e).__name__}: {str(e)[:400]}"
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
            ans = str(out.get("answer") or "").strip()
            def fold(x):
                return " ".join(x.split()).casefold()
            if ans and len(body) >= 200000 and fold(ans) not in fold(out["final_text"]):
                around = page.evaluate(ANSWER_AROUND_JS, ans)
                if around:
                    out["full_text"] = around
            out["final_title"] = page.title()
            o = _observe(page)
            out["final_links"] = o.get("links")
            out["final_controls"] = o.get("controls")
        except Exception:
            out["final_text"] = ""
    finally:
        ctx.close()
    return out
# --- end helpers ---
