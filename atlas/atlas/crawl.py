"""First-visit crawl: DOM digests, network traffic under each page, and GET-form probes. No model calls."""
from __future__ import annotations

import json
import os
import re
import time
from collections import Counter
from pathlib import Path
from urllib.parse import urldefrag, urljoin, urlparse, parse_qsl, unquote
from urllib.robotparser import RobotFileParser

from playwright.sync_api import sync_playwright

from .auth import LOGIN_URL, ctx_kwargs, logged_out
from .siteprobe import verdict as site_verdict

DIGEST_JS = (Path(__file__).parent / "digest.js").read_text(encoding="utf-8")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"  # browser tier = plain Chrome UA, same as the CU harness
def _bounded_scroll_wait_ms(value) -> int:
    try:
        ms = int(value)
    except (TypeError, ValueError):
        ms = 500
    return min(5000, max(0, ms))


SCROLL_WAIT_MS = _bounded_scroll_wait_ms(os.environ.get("ATLAS_SCROLL_WAIT_MS", "500"))
SCROLLABLE_CHECK_JS = r"""() => {
  const de = document.documentElement;
  return !!(de && de.scrollHeight > ((window.innerHeight || de.clientHeight || 0) + 2));
}"""
SCROLL_STATE_JS = r"""(itemSelectors) => {
  const de = document.documentElement, body = document.body || de;
  const height = Math.max(de ? de.scrollHeight : 0, body ? body.scrollHeight : 0);
  const client = window.innerHeight || (de && de.clientHeight) || 0;
  const loadingish = (el) => /\b(loading|spinner|please wait)\b/i.test([
    el.id || '', typeof el.className === 'string' ? el.className : '', el.getAttribute('role') || '',
    el.getAttribute('aria-label') || '', (el.textContent || '').slice(0, 100),
  ].join(' '));
  const count = (sel) => {
    try { return [...document.querySelectorAll(sel)].filter((el) => !loadingish(el)).length; } catch (e) { return 0; }
  };
  const items = count('li, article, tr, [role=listitem], [role=row]');
  return {height, client, y: window.scrollY || 0, items, item_counts: (itemSelectors || []).map(count)};
}"""
SCROLL_TO_BOTTOM_JS = r"""() => {
  const de = document.documentElement, body = document.body || de;
  const height = Math.max(de ? de.scrollHeight : 0, body ? body.scrollHeight : 0);
  window.scrollTo({top: height, left: 0, behavior: 'instant'});
}"""
SCROLL_CHANGED_JS = r"""({counts, items, selectors, useItems}) => {
  const loadingish = (el) => /\b(loading|spinner|please wait)\b/i.test([
    el.id || '', typeof el.className === 'string' ? el.className : '', el.getAttribute('role') || '',
    el.getAttribute('aria-label') || '', (el.textContent || '').slice(0, 100),
  ].join(' '));
  const count = (sel) => {
    try { return [...document.querySelectorAll(sel)].filter((el) => !loadingish(el)).length; } catch (e) { return 0; }
  };
  const now = (selectors || []).map(count);
  if (now.some((n, i) => n > ((counts || [])[i] || 0))) return true;
  return !!useItems && count('li, article, tr, [role=listitem], [role=row]') > items;
}"""


# A locale / currency path prefix: en, de, en-us, en-usd, pt-BR, zh_CN (not a word like "docs" or "api").
LOCALE = re.compile(r"^[a-z]{2}(?:[-_][A-Za-z]{2,4})?$")
CRAWL_BUDGET_S = float(os.environ.get("ATLAS_CRAWL_BUDGET_S", "60"))  # wall time, then map what we have
CRAWL_MIN_PAGES = 6


def shape(url: str) -> str:
    """Coarse URL shape used to spread the crawl over different kinds of page."""
    p = urlparse(url)
    segs = [s for s in p.path.split("/") if s]
    if segs and LOCALE.match(segs[0]):  # /en-usd/products/x is the same kind of page as /products/x; /en-usd as /
        segs = segs[1:]
    first = segs[0] if segs else ""
    last = segs[-1] if segs else ""
    m = re.match(r"^([A-Za-z]+):(?!_)", unquote(last))  # namespace (Category:X), not a title with a colon
    ns = m.group(1) + ":" if m else ""
    fname = re.sub(r"\d+", "0", last) if re.search(r"\.(html?|php|aspx?|jsp)$", last) else ""
    fname = re.sub(r"^[a-z0-9-]+(?=-0\.html$)", "w", fname)
    q = ",".join(sorted(k for k, _ in parse_qsl(p.query)))
    return f"{first}|{len(segs)}|{ns}|{fname}|{q}"


def json_shape(obj, depth=0):
    """Key structure of a JSON value (for network fingerprints)."""
    if depth > 2:
        return type(obj).__name__
    if isinstance(obj, dict):
        return {k: json_shape(v, depth + 1) for k, v in list(obj.items())[:25]}
    if isinstance(obj, list):
        return [json_shape(obj[0], depth + 1)] if obj else []
    return type(obj).__name__


def _sample(obj, depth=0):
    """Small sample of a JSON value so a sub-agent can name fields."""
    if isinstance(obj, dict):
        return {k: _sample(v, depth + 1) for k, v in list(obj.items())[:12]} if depth < 3 else "{…}"
    if isinstance(obj, list):
        return [_sample(x, depth + 1) for x in obj[:2]]
    if isinstance(obj, str):
        return obj[:60]
    return obj


class Recorder:
    """Collects JSON/XHR responses for one page load."""

    def __init__(self, page):
        self.items = []
        page.on("response", self._on)

    def _on(self, resp):
        try:
            req = resp.request
            ct = resp.headers.get("content-type", "")
            if req.resource_type in ("xhr", "fetch") or "json" in ct:
                self.items.append((req.method, resp.url, resp.status, ct, resp))
        except Exception:
            pass

    def drain(self):
        out = []
        for method, url, status, ct, resp in self.items:
            rec = {"method": method, "url": url, "status": status, "ctype": ct.split(";")[0]}
            if "json" in ct and status == 200:
                try:
                    body = json.loads(resp.body())
                    rec["shape"] = json_shape(body)
                    rec["sample"] = _sample(body)
                except Exception:
                    pass
            out.append(rec)
        self.items = []
        return out


def _browser_context_kwargs() -> dict:
    return {
        "user_agent": UA,
        "viewport": {"width": 1280, "height": 900},
        **ctx_kwargs(),
        "service_workers": "block",
    }


def _select_controls_blocked(digest: dict, status: int | None) -> bool:
    parsed = urlparse(digest.get("url", ""))
    login_route = any(LOGIN_URL.search(part or "") for part in (parsed.path, parsed.fragment))
    return bool(login_route) or site_verdict(status, digest.get("title", "")) == "bot_challenge"


def _item_selectors(digest: dict) -> list[str]:
    out = []
    for group in digest.get("item_groups") or []:
        sel = group.get("item_sel")
        if sel and sel not in out:
            out.append(sel)
    return out[:8]


_SCROLL_GUARD_ATTR = "_atlas_scroll_readonly_guard"


def _install_scroll_readonly_guard(page) -> dict:
    context = page.context
    state = getattr(context, _SCROLL_GUARD_ATTR, None)
    if state is not None:
        return state
    state = {"aborted": [], "allowed_pages": [], "allow_next_page": False}

    def guard(route):
        request = route.request
        try:
            request_page = request.frame.page
        except Exception:
            request_page = None
        if request_page in state["allowed_pages"]:
            route.fallback()
            return
        navigation = bool(request.is_navigation_request())
        if request.method != "GET" or navigation:
            if len(state["aborted"]) < 10:
                state["aborted"].append({"method": request.method, "url": request.url[:160], "navigation": navigation})
            if state.get("meta") is not None:
                state["meta"]["aborted_requests"] = state["aborted"]
            route.abort()
        else:
            route.fallback()

    def close_popup(popup):
        if state["allow_next_page"]:
            state["allow_next_page"] = False
            state["allowed_pages"].append(popup)
            return
        try:
            popup.close()
        except Exception:
            pass

    try:
        context.route("**/*", guard)
        context.on("page", close_popup)
    except Exception:
        try:
            context.unroute("**/*", guard)
        except Exception:
            pass
        raise
    state["guard"] = guard
    state["close_popup"] = close_popup
    setattr(context, _SCROLL_GUARD_ATTR, state)
    return state


def _new_unguarded_context_page(page):
    context = page.context
    state = getattr(context, _SCROLL_GUARD_ATTR, None)
    if state is None:
        return context.new_page()
    state["allow_next_page"] = True
    try:
        probe_page = context.new_page()
    except Exception:
        state["allow_next_page"] = False
        raise
    state["allow_next_page"] = False
    if probe_page not in state["allowed_pages"]:
        state["allowed_pages"].append(probe_page)
    return probe_page


def _scroll_discovery(page, digest: dict, resp, url: str) -> tuple[bool, dict]:
    """One bounded read-only scroll probe. Scrolling is the only interaction: no clicks, no form submits, and no
    retries when the page cannot grow. Returns (redigest?, metadata)."""
    meta = {"attempted": False, "steps": 0, "changed": False}
    try:
        status = resp.status if resp else None
        method = resp.request.method if resp else ""
        if not resp or method != "GET" or status is None or status >= 400:
            meta["reason"] = "not-a-readable-get"
            return False, meta
        if site_verdict(status, digest.get("title", "")) in ("site_down", "bot_challenge", "refused"):
            meta["reason"] = "blocked-or-error"
            return False, meta
        if not page.evaluate(SCROLLABLE_CHECK_JS):
            meta["reason"] = "not-scrollable"
            return False, meta
        selectors = _item_selectors(digest)
        before = page.evaluate(SCROLL_STATE_JS, selectors)
        if not digest.get("item_groups") and before["items"] < 2:
            meta["reason"] = "no-repeated-items"
            return False, meta
        if logged_out(page, requested=url) or logged_out(page):
            meta["reason"] = "signed-out"
            return False, meta
        meta["attempted"] = True
        meta["steps"] = 1
        wait_ms = _bounded_scroll_wait_ms(SCROLL_WAIT_MS)
        before_url = page.url
        state = _install_scroll_readonly_guard(page)
        state["aborted"].clear()
        state["meta"] = meta
        aborted = state["aborted"]
        page.evaluate(SCROLL_TO_BOTTOM_JS)
        if wait_ms > 0:
            try:
                page.wait_for_function(SCROLL_CHANGED_JS, arg={
                    "counts": before["item_counts"], "items": before["items"],
                    "selectors": selectors, "useItems": True,
                }, timeout=wait_ms)
            except Exception:
                pass
        after = page.evaluate(SCROLL_STATE_JS, selectors)
        deltas = [max(0, a - b) for a, b in zip(after["item_counts"], before["item_counts"])]
        structural_delta = max(0, after["items"] - before["items"])
        new_items = max(deltas + [structural_delta])
        changed = new_items > 0
        if aborted:
            meta["aborted_requests"] = aborted
        meta.update({"changed": changed, "new_items": new_items, "wait_ms": wait_ms})
        after_url = page.url
        if after_url != before_url:
            meta.update({"changed": False, "reason": "url-changed", "url_before": before_url, "url_after": after_url})
            return False, meta
        return changed, meta
    except Exception as e:
        meta["error"] = str(e)[:160]
        return False, meta


def visit(page, rec: Recorder, url: str) -> dict:
    t0 = time.perf_counter()
    resp = page.goto(url, wait_until="domcontentloaded", timeout=30000)
    try:
        page.wait_for_load_state("networkidle", timeout=4000)
    except Exception:
        pass
    d = page.evaluate(DIGEST_JS)
    changed, scroll_meta = _scroll_discovery(page, d, resp, url)
    if changed:
        d = page.evaluate(DIGEST_JS)
    status = resp.status if resp else None
    if _select_controls_blocked(d, status):
        d["select_controls"] = []
    d["scroll_discovery"] = scroll_meta
    d["status"] = status
    d["requested_url"] = url
    d["load_s"] = round(time.perf_counter() - t0, 2)
    d["network"] = rec.drain()
    d["shape"] = shape(d["url"])
    return d


def probe_forms(page, rec: Recorder, digest: dict, terms: list[str]) -> list[dict]:
    """Type into GET search forms to see the requests fired under the page (autocomplete) and where submit lands.
    POST forms are never touched (mapping is read-only)."""
    probes = []
    for form in digest.get("forms", []):
        if form["method"] != "get":
            continue
        # Only SEARCH-like inputs are probed (type=search, or named/labelled search/query/find). Typing into a
        # username or email field and pressing Enter would submit someone's form: mapping stays read-only.
        def searchy(i):
            return i["type"] == "search" or re.search(r"(?i)search|query|^q$|find|keyword", " ".join(
                str(i.get(k) or "") for k in ("name", "id", "placeholder", "aria", "label")))

        text_inputs = [i for i in form["inputs"] if i["type"] in ("text", "search") and i.get("visible") and searchy(i)]
        if not text_inputs or not terms:
            continue
        inp = text_inputs[0]
        for term in terms:
            probes.append(_probe_one(page, rec, digest, form, inp, term))
        break  # one search form is enough
    return probes


def _probe_one(page, rec, digest, form, inp, term):
    probe_context = None
    try:
        probe_page = _new_unguarded_context_page(page)
    except Exception:
        browser = page.context.browser
        if browser is None:
            raise
        probe_context = browser.new_context(**_browser_context_kwargs())
        probe_page = probe_context.new_page()
    probe_rec = Recorder(probe_page)
    try:
        probe_page.goto(digest["url"], wait_until="domcontentloaded", timeout=30000)
        probe_rec.drain()
        probe_page.click(inp["sel"], timeout=5000)
        probe_page.wait_for_timeout(600)  # some sites swap the input for a widget on focus; type into whatever has focus
        probe_page.keyboard.type(term, delay=90)
        probe_page.wait_for_timeout(1800)
        typing = probe_rec.drain()
        focused = probe_page.evaluate(r"() => { const a = document.activeElement; return a ? a.tagName.toLowerCase() + (a.id ? '#' + a.id : '') + (a.className && typeof a.className === 'string' ? '.' + a.className.trim().split(/\s+/).join('.') : '') : null; }")
        probe_page.keyboard.press("Enter")
        probe_page.wait_for_load_state("domcontentloaded", timeout=15000)
        probe_page.wait_for_timeout(800)
        return {"form_sel": form["sel"], "input_sel": inp["sel"], "input_name": inp["name"],
                "action": form["action"], "term": term, "focused_after_click": focused, "typing_requests": typing,
                "landed_url": probe_page.url, "submit_requests": probe_rec.drain()}
    except Exception as e:
        return {"form_sel": form["sel"], "input_sel": inp["sel"], "term": term, "error": str(e)[:200]}
    finally:
        try:
            probe_page.close()
        except Exception:
            pass
        if probe_context:
            try:
                probe_context.close()
            except Exception:
                pass


class Robots:
    """robots.txt per host: Disallow rules for discovered links and form probes, and Crawl-delay. Seeds (the task's
    start URL) are always loaded: that is the user's own request, not crawling. An unreadable robots.txt allows all."""

    def __init__(self, log=print):
        self._by_host: dict[str, RobotFileParser | None] = {}
        self.log = log

    def _get(self, url: str) -> RobotFileParser | None:
        p = urlparse(url)
        host = f"{p.scheme}://{p.netloc}"
        if host not in self._by_host:
            import urllib.request
            rp = RobotFileParser()
            try:
                req = urllib.request.Request(host + "/robots.txt", headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=10) as r:
                    rp.parse(r.read().decode("utf-8", "replace").splitlines())
            except Exception:
                rp = None
            self._by_host[host] = rp
            if rp is not None and rp.crawl_delay("*"):
                self.log(f"  robots.txt {host}: Crawl-delay {rp.crawl_delay('*')} s")
        return self._by_host[host]

    def allowed(self, url: str) -> bool:
        rp = self._get(url)
        return rp is None or rp.can_fetch("*", url)

    def delay(self, url: str) -> float:
        rp = self._get(url)
        try:
            return float((rp and rp.crawl_delay("*")) or 0)
        except (TypeError, ValueError):
            return 0.0


def crawl(site: str, cfg: dict, log=print) -> dict:
    allow, deny = re.compile(cfg["allow"]), re.compile(cfg["deny"])
    max_pages, per_shape = cfg["max_pages"], cfg["per_shape"]
    queue = list(cfg["seeds"])
    robots = Robots(log)
    robot_delay = max((robots.delay(u) for u in queue), default=0.0)
    delay = max(cfg.get("delay_s", 1.0), robot_delay)
    if robot_delay > 2:  # honour Crawl-delay; keep the crawl to about 5 minutes by mapping fewer pages
        max_pages = min(max_pages, max(CRAWL_MIN_PAGES, int(300 / robot_delay)))
        log(f"  crawl-delay {robot_delay:.0f} s: max {max_pages} pages")
    seen_urls, shape_n = set(), Counter()
    errors: list[dict] = []  # pages that failed to load (kept so "no map" can say why)
    pages, probes = [], []
    t0 = time.perf_counter()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        ctx = page = None
        while queue and len(pages) < max_pages:
            if time.perf_counter() - t0 > CRAWL_BUDGET_S and len(pages) >= CRAWL_MIN_PAGES:
                log(f"  crawl budget {CRAWL_BUDGET_S:.0f} s reached at {len(pages)} pages")
                break
            # Fresh context per page: session state (e.g. "recently viewed" strips) must not leak into the map.
            if ctx:
                ctx.close()
            ctx = browser.new_context(**_browser_context_kwargs())
            page = ctx.new_page()
            rec = Recorder(page)
            # Prefer the URL whose shape we've seen least: spreads the crawl over page kinds.
            queue.sort(key=lambda u: shape_n[shape(u)])
            url = queue.pop(0)
            if url in seen_urls or shape_n[shape(url)] >= per_shape:
                continue
            seen_urls.add(url)
            try:
                d = visit(page, rec, url)
            except Exception as e:
                log(f"  ! {url}: {str(e)[:120]}")
                errors.append({"url": url, "error": str(e).splitlines()[0][:200]})
                continue
            final = urldefrag(d["url"])[0]
            if cfg.get("signed_in") and logged_out(page, requested=url):
                # Never map signed-out pages under a signed-in key: the sign-in expired or the link logs out.
                raise RuntimeError(f"SIGNED_OUT during signed-in crawl at {final} (sign in again, then re-map)")
            if final != url and final in seen_urls:
                continue
            seen_urls.add(final)
            shape_n[d["shape"]] += 1
            pages.append(d)
            log(f"  [{len(pages):>2}] {d['status']} {d['load_s']:>4}s {final[:100]}")
            for g in d["link_groups"]:
                for h in g["hrefs"]:
                    h = urldefrag(h)[0]
                    if allow.search(h) and not deny.search(h) and h not in seen_urls and h not in queue \
                            and robots.allowed(h):
                        queue.append(h)
            forms = [f for f in d.get("forms") or [] if robots.allowed(urljoin(final, f.get("action") or final))]
            if cfg.get("probe_terms") and not probes and forms:
                probes = probe_forms(page, rec, {**d, "forms": forms}, cfg["probe_terms"])
                for p in probes:
                    log(f"  probe {p.get('input_sel')}: {len(p.get('typing_requests', []))} requests while typing, landed {p.get('landed_url', p.get('error'))}")
            time.sleep(delay)
        # Where search lands is a page kind too (results page), even if the crawl's allow/deny rules exclude it.
        for pr in probes:
            u = pr.get("landed_url")
            if u and u not in seen_urls and robots.allowed(u):
                ctx.close()
                ctx = browser.new_context(**_browser_context_kwargs())
                page = ctx.new_page()
                rec = Recorder(page)
                try:
                    d = visit(page, rec, u)
                    d["via_probe"] = pr["term"]
                    pages.append(d)
                    seen_urls.add(u)
                    log(f"  [probe] {d['status']} {u[:100]}")
                except Exception as e:
                    log(f"  ! probe landing {u}: {str(e)[:80]}")
                time.sleep(delay)
        browser.close()
    return {"site": site, "pages": pages, "probes": probes, "errors": errors, "crawl_s": round(time.perf_counter() - t0, 1)}
