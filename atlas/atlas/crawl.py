"""First-visit crawl: DOM digests, network traffic under each page, and GET-form probes. No model calls."""
from __future__ import annotations

import inspect
import json
import os
import re
import time
from collections import Counter
from pathlib import Path
from urllib.parse import urljoin, urlparse, parse_qsl, unquote
from urllib.robotparser import RobotFileParser

from playwright.sync_api import sync_playwright

from .auth import ctx_kwargs, logged_out
from .sites import same_host, spa_url_key

DIGEST_JS = (Path(__file__).parent / "digest.js").read_text(encoding="utf-8")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"  # browser tier = plain Chrome UA, same as the CU harness


# A locale / currency path prefix: en, de, en-us, en-usd, pt-BR, zh_CN (not a word like "docs" or "api").
LOCALE = re.compile(r"^[a-z]{2}(?:[-_][A-Za-z]{2,4})?$")
CRAWL_BUDGET_S = float(os.environ.get("ATLAS_CRAWL_BUDGET_S", "60"))  # wall time, then map what we have
CRAWL_MIN_PAGES = 6
BLOCK_TYPES = {"image", "media", "font"}


def _accepted_kwargs(fn, kwargs: dict) -> dict:
    """Drop optional tuning kwargs a test double with the old fixed signature cannot accept."""
    try:
        params = list(inspect.signature(fn).parameters.values())
    except (TypeError, ValueError):
        return kwargs
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params):
        return kwargs
    return {k: v for k, v in kwargs.items() if any(p.name == k for p in params)}


def install_block_media(ctx) -> None:
    """Abort heavyweight resources on a context; CSS, JS, XHR/fetch and documents still load."""
    def block(route):
        if route.request.resource_type in BLOCK_TYPES:
            route.abort()
        else:
            route.continue_()
    ctx.route("**/*", block)


def canonical_url(url: str) -> str:
    """Crawl dedup key: ordinary fragments are noise, but #/route and #!route are SPA pages."""
    return spa_url_key(url)


def _origin(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}"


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
    hash_segs = [s for s in p.fragment.lstrip("/!").split("/") if s] if p.fragment.startswith(("/", "!")) else []
    hash_first = hash_segs[0] if hash_segs else ""
    return f"{first}|{len(segs)}|{ns}|{fname}|{q}|{hash_first}"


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
        self.documents = []
        page.on("response", self._on)

    def _on(self, resp):
        try:
            req = resp.request
            ct = resp.headers.get("content-type", "")
            if req.resource_type == "document":
                self.documents.append({"method": req.method, "url": resp.url, "status": resp.status})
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

    def drain_documents(self):
        out, self.documents = self.documents, []
        return out


def visit(page, rec: Recorder, url: str, settle_ms: int = 4000) -> dict:
    t0 = time.perf_counter()
    resp = page.goto(url, wait_until="domcontentloaded", timeout=30000)
    try:
        page.wait_for_load_state("networkidle", timeout=settle_ms)
    except Exception:
        pass
    d = page.evaluate(DIGEST_JS)
    d["status"] = resp.status if resp else None
    d["requested_url"] = url
    d["load_s"] = round(time.perf_counter() - t0, 2)
    d["network"] = rec.drain()
    d["shape"] = shape(d["url"])
    return d


def probe_forms(page, rec: Recorder, digest: dict, terms: list[str],
                typing_wait_ms: int = 1800, submit_wait_ms: int = 800,
                before_navigate=None, after_navigate=None) -> list[dict]:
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
            probe = _probe_one(page, rec, digest, form, inp, term,
                               typing_wait_ms=typing_wait_ms, submit_wait_ms=submit_wait_ms,
                               before_navigate=before_navigate, after_navigate=after_navigate)
            if probe is None:
                break
            probes.append(probe)
        break  # one search form is enough
    return probes


def _probe_one(page, rec, digest, form, inp, term, typing_wait_ms: int = 1800,
                submit_wait_ms: int = 800, before_navigate=None, after_navigate=None):
    def allowed(url):
        return before_navigate(url) if before_navigate is not None else True

    def navigated(url):
        if after_navigate is not None:
            after_navigate(url)

    def finish_navigation(target):
        navigated(target)
        try:
            landed = page.url
        except Exception:
            landed = ""
        if landed and _origin(landed) != _origin(target):
            navigated(landed)

    source_url = digest.get("url") or ""
    submit_url = urljoin(source_url, form.get("action") or source_url)
    if not allowed(source_url):
        return None
    try:
        try:
            page.goto(digest["url"], wait_until="domcontentloaded", timeout=30000)
        finally:
            finish_navigation(source_url)
        rec.drain()
        rec.drain_documents()
        page.click(inp["sel"], timeout=5000)
        page.wait_for_timeout(600)  # some sites swap the input for a widget on focus; type into whatever has focus
        page.keyboard.type(term, delay=90)
        page.wait_for_timeout(typing_wait_ms)
        typing = rec.drain()
        typing_documents = rec.drain_documents()
        focused = page.evaluate(r"() => { const a = document.activeElement; return a ? a.tagName.toLowerCase() + (a.id ? '#' + a.id : '') + (a.className && typeof a.className === 'string' ? '.' + a.className.trim().split(/\s+/).join('.') : '') : null; }")
        if not allowed(submit_url):
            return None
        try:
            page.keyboard.press("Enter")
            page.wait_for_load_state("domcontentloaded", timeout=15000)
            page.wait_for_timeout(submit_wait_ms)
        finally:
            finish_navigation(submit_url)
        submit = rec.drain()
        submit_documents = rec.drain_documents()
        return {"form_sel": form["sel"], "input_sel": inp["sel"], "input_name": inp["name"],
                "source_page": digest["url"], "form_action": form["action"],
                "action": form["action"], "term": term, "focused_after_click": focused, "typing_requests": typing,
                "typing_documents": typing_documents, "landed_url": page.url, "submit_requests": submit,
                "submit_documents": submit_documents, "document_requests": typing_documents + submit_documents}
    except Exception as e:
        return {"form_sel": form["sel"], "input_sel": inp["sel"], "source_page": digest.get("url", ""),
                "form_action": form.get("action", ""), "term": term, "error": str(e)[:200]}


class Robots:
    """robots.txt per host: Disallow rules for appended seeds, discovered links and form probes, and Crawl-delay.
    The first seed (the task's own start URL) is always loaded; an unreadable robots.txt allows all."""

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


def crawl(site: str, cfg: dict, log=print, anonymous: bool = False) -> dict:
    allow, deny = re.compile(cfg["allow"]), re.compile(cfg["deny"])
    max_pages, per_shape = cfg["max_pages"], cfg["per_shape"]
    crawl_budget_s = float(cfg.get("crawl_budget_s", CRAWL_BUDGET_S))
    min_pages = int(cfg.get("min_pages", CRAWL_MIN_PAGES))
    settle_ms = int(cfg.get("settle_ms", 4000))
    block_media = bool(cfg.get("block_media", False))
    probe_typing_wait_ms = int(cfg.get("probe_typing_wait_ms", 1800))
    probe_submit_wait_ms = int(cfg.get("probe_submit_wait_ms", 800))
    queue = [canonical_url(u) for u in cfg["seeds"]]
    root_seed = queue[0] if queue else None
    robots = Robots(log)
    configured_delay = float(cfg.get("delay_s", 1.0))
    seed_robot_delay = max((robots.delay(u) for u in queue), default=0.0)
    if seed_robot_delay > 2:  # honour Crawl-delay; keep the crawl to about 5 minutes by mapping fewer pages
        max_pages = min(max_pages, max(min_pages, int(300 / seed_robot_delay)))
        log(f"  crawl-delay {seed_robot_delay:.0f} s: max {max_pages} pages")
    seen_urls, shape_n = set(), Counter()
    errors: list[dict] = []  # pages that failed to load (kept so "no map" can say why)
    pages, probes = [], []
    t0 = time.perf_counter()
    next_allowed_by_origin: dict[str, float] = {}
    delays_by_origin: dict[str, float] = {}
    last_navigation_by_origin: dict[str, float] = {}
    last_navigation_at = None

    def _budget_left():
        return max(0.0, crawl_budget_s - (time.perf_counter() - t0))

    def _delay_for(url):
        origin = _origin(url)
        robot_delay = robots.delay(url)
        delays_by_origin[origin] = robot_delay
        return origin, robot_delay, max(configured_delay, robot_delay)

    def _respect_delay(url, budget_left):
        origin, robot_delay, origin_delay = _delay_for(url)
        if origin_delay <= 0:
            return True
        wait_s = next_allowed_by_origin.get(origin, 0.0) - time.monotonic()
        if wait_s <= 0:
            return True
        if robot_delay > 0 and min_pages == 1 and wait_s > budget_left and len(pages) >= min_pages:
            return False
        time.sleep(wait_s)
        return True

    def _mark_navigation(url):
        nonlocal last_navigation_at
        origin, _, origin_delay = _delay_for(url)
        at = time.monotonic()
        last_navigation_at = at
        last_navigation_by_origin[origin] = at
        if origin_delay > 0:
            next_allowed_by_origin[origin] = at + origin_delay

    def before_navigate(url):
        return _respect_delay(url, _budget_left())

    def visit_throttled(page, rec, url):
        if not before_navigate(url):
            return None
        d = None
        try:
            d = visit(page, rec, url, **_accepted_kwargs(visit, {"settle_ms": settle_ms}))
            return d
        finally:
            _mark_navigation(url)
            final_url = (d or {}).get("url")
            if final_url and _origin(final_url) != _origin(url):
                _mark_navigation(final_url)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        ctx = page = None

        def new_context():
            c = browser.new_context(user_agent=UA, viewport={"width": 1280, "height": 900},
                                    **ctx_kwargs(anonymous=anonymous))
            if block_media:
                install_block_media(c)
            return c

        while queue and len(pages) < max_pages:
            if time.perf_counter() - t0 >= crawl_budget_s and len(pages) >= min_pages:
                log(f"  crawl budget {crawl_budget_s:.0f} s reached at {len(pages)} pages")
                break
            # Fresh context per page: session state (e.g. "recently viewed" strips) must not leak into the map.
            if ctx:
                ctx.close()
            ctx = new_context()
            page = ctx.new_page()
            rec = Recorder(page)
            # Prefer the URL whose shape we've seen least: spreads the crawl over page kinds.
            queue.sort(key=lambda u: shape_n[shape(u)])
            url = canonical_url(queue.pop(0))
            if url != root_seed and not robots.allowed(url):
                log(f"  robots.txt disallows seed {url[:100]}; skipped")
                continue
            if url in seen_urls or shape_n[shape(url)] >= per_shape:
                continue
            seen_urls.add(url)
            try:
                d = visit_throttled(page, rec, url)
            except Exception as e:
                log(f"  ! {url}: {str(e)[:120]}")
                errors.append({"url": url, "error": str(e).splitlines()[0][:200]})
                continue
            if d is None:
                log(f"  crawl-delay {_delay_for(url)[2]:.0f} s would exceed the {crawl_budget_s:.0f} s budget; skipped")
                continue
            final = canonical_url(d["url"])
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
                    h = canonical_url(h)
                    if allow.search(h) and not deny.search(h) and h not in seen_urls and h not in queue \
                            and robots.allowed(h):
                        queue.append(h)
            forms = [f for f in d.get("forms") or [] if robots.allowed(urljoin(final, f.get("action") or final))]
            probe_budget_open = time.perf_counter() - t0 < crawl_budget_s * 0.75 or min_pages > 1
            if cfg.get("probe_terms") and not probes and forms and probe_budget_open:
                probe_kwargs = _accepted_kwargs(probe_forms, {"typing_wait_ms": probe_typing_wait_ms,
                                                              "submit_wait_ms": probe_submit_wait_ms,
                                                              "before_navigate": before_navigate,
                                                              "after_navigate": _mark_navigation})
                probes = probe_forms(page, rec, {**d, "forms": forms}, cfg["probe_terms"], **probe_kwargs)
                for p in probes:
                    log(f"  probe {p.get('input_sel')}: {len(p.get('typing_requests', []))} requests while typing, landed {p.get('landed_url', p.get('error'))}")
            elapsed = time.perf_counter() - t0
            budget_reached = elapsed >= crawl_budget_s and len(pages) >= min_pages
            if len(pages) >= max_pages or not queue or budget_reached:
                if budget_reached:
                    log(f"  crawl budget {crawl_budget_s:.0f} s reached at {len(pages)} pages")
                break
            pending_waits = []
            for next_url in queue:
                if next_url in seen_urls or shape_n[shape(next_url)] >= per_shape:
                    continue
                next_origin, _, _ = _delay_for(next_url)
                pending_waits.append(max(0.0, next_allowed_by_origin.get(next_origin, 0.0) - time.monotonic()))
            if pending_waits and len(pages) >= min_pages and min(pending_waits) > _budget_left():
                log(f"  crawl-delay would exceed the {crawl_budget_s:.0f} s budget; "
                    f"stopping after {len(pages)} page(s)")
                break
        # Where search lands is a page kind too (results page), even if the crawl's allow/deny rules exclude it.
        root_url = cfg.get("base_url") or root_seed or ""
        for pr in probes:
            u = canonical_url(pr.get("landed_url") or "")
            if u and u not in seen_urls and same_host(u, root_url) and robots.allowed(u):
                if time.perf_counter() - t0 >= crawl_budget_s and len(pages) >= min_pages:
                    log(f"  crawl budget {crawl_budget_s:.0f} s reached before a probe landing; skipped")
                    break
                if ctx:
                    ctx.close()
                ctx = new_context()
                page = ctx.new_page()
                rec = Recorder(page)
                try:
                    d = visit_throttled(page, rec, u)
                    if d is None:
                        log(f"  crawl delay {_delay_for(u)[2]:.0f} s would exceed the budget before a probe landing; skipped")
                        break
                    d["via_probe"] = pr["term"]
                    pages.append(d)
                    seen_urls.add(u)
                    log(f"  [probe] {d['status']} {u[:100]}")
                except Exception as e:
                    log(f"  ! probe landing {u}: {str(e)[:80]}")
        browser.close()
    return {"site": site, "base_url": cfg.get("base_url"), "pages": pages, "probes": probes, "errors": errors,
            "robot_delay_s": max(delays_by_origin.values(), default=0.0),
            "robot_delays_by_origin": dict(delays_by_origin),
            "last_navigation_monotonic": last_navigation_at,
            "last_navigation_by_origin": dict(last_navigation_by_origin),
            "crawl_s": round(time.perf_counter() - t0, 1)}
