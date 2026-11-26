"""First-visit crawl: DOM digests, network traffic under each page, and GET-form probes. No model calls."""
from __future__ import annotations

import contextlib
import json
import os
import re
import time
from collections import Counter
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urldefrag, urljoin, urlparse
from urllib.robotparser import RobotFileParser

from playwright.sync_api import sync_playwright

from .auth import LOGIN_URL, ctx_kwargs, logged_out

DIGEST_JS = (Path(__file__).parent / "digest.js").read_text(encoding="utf-8")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"  # browser tier = plain Chrome UA, same as the CU harness
MAX_JSON_BODY_BYTES = 256 * 1024
DESTRUCTIVE_FORM_ACTION = re.compile(r"(?i)(delete|remove|logout|signout|sign-?out|unsubscribe|buy|pay|order|checkout)")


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
                    try:
                        declared = int(resp.headers.get("content-length") or 0)
                    except (TypeError, ValueError):
                        declared = 0
                    if declared > MAX_JSON_BODY_BYTES:
                        rec["body_truncated"] = True
                    else:
                        raw = resp.body()
                        if len(raw) > MAX_JSON_BODY_BYTES:
                            rec["body_truncated"] = True
                        else:
                            body = json.loads(raw)
                            rec["shape"] = json_shape(body)
                            rec["sample"] = _sample(body)
                except Exception:
                    pass
            out.append(rec)
        self.items = []
        return out


def visit(page, rec: Recorder, url: str) -> dict:
    t0 = time.perf_counter()
    resp = page.goto(url, wait_until="domcontentloaded", timeout=30000)
    try:
        page.wait_for_load_state("networkidle", timeout=4000)
    except Exception:
        pass
    d = page.evaluate(DIGEST_JS)
    d["status"] = resp.status if resp else None
    d["requested_url"] = url
    d["load_s"] = round(time.perf_counter() - t0, 2)
    d["network"] = rec.drain()
    d["shape"] = shape(d["url"])
    return d


def probe_request_allowed(method: str, url: str, allow, deny, robots: "Robots", *,
                          page_url: str | None = None) -> bool:
    """A form-probe request may only be a read-only method inside crawl/robots policy (and same-origin +
    non-destructive when checked against the probed page)."""
    if method.upper() not in ("GET", "HEAD", "OPTIONS"):
        return False
    try:
        if urlparse(url).scheme not in ("http", "https"):
            return False
        if page_url and not form_action_allowed(page_url, url, allow, deny):
            return False
        return bool(allow.search(url)) and not deny.search(url) and not DESTRUCTIVE_FORM_ACTION.search(url) and robots.allowed(url)
    except Exception:
        return False


class CrawlRequestPolicy:
    def __init__(self, page, allow, deny, robots: "Robots", url: str, *, seed=False, landing=False):
        self.allow, self.deny, self.robots = allow, deny, robots
        self.seed = urldefrag(url)[0] if seed else None
        self.navigation_origin = url if landing else None
        self.document_url = url
        self.probe_origin = None
        self.blocked_document = None
        self.session = page.context.new_cdp_session(page)
        self.session.on("Fetch.requestPaused", self._request)
        # Playwright routes only see the first URL of a redirect chain. Chromium pauses each hop.
        self.session.send("Fetch.enable")
        page.context.route("**/*", lambda route: self._page_only(route, page))
        page.on("popup", self._close_popup)

    @staticmethod
    def _page_only(route, page):
        # A popup's first navigation can reach the network before Playwright emits "popup".
        # Only the main frame is attached to our per-hop interceptor.
        try:
            own_frame = route.request.frame == page.main_frame
        except Exception:
            own_frame = False
        if own_frame:
            route.continue_()
        else:
            route.abort()

    @staticmethod
    def _close_popup(popup):
        with contextlib.suppress(Exception):
            popup.close()

    def allowed(self, method, url, document, redirected):
        if document and self.seed is not None and not redirected and method == "GET" and url == self.seed:
            self.seed = None
            return not self.deny.search(url) and bool(self.allow.search(url))
        if document or self.probe_origin:
            return probe_request_allowed(method, url, self.allow, self.deny, self.robots,
                                         page_url=self.probe_origin or self.navigation_origin)
        if (method not in ("GET", "HEAD", "OPTIONS") or _origin(url) != _origin(self.document_url)
                or DESTRUCTIVE_FORM_ACTION.search(url)):
            return False
        return self.robots.allowed(url)

    def _request(self, event):
        req = event["request"]
        document = event["resourceType"] == "Document"
        url = urldefrag(req["url"])[0]
        params = {"requestId": event["requestId"]}
        if self.allowed(req["method"], url, document, bool(event.get("redirectedRequestId"))):
            if document:
                self.document_url = url
            self.session.send("Fetch.continueRequest", params)
        else:
            if document:
                self.blocked_document = url
            self.session.send("Fetch.failRequest", {**params, "errorReason": "BlockedByClient"})


def probe_forms(page, rec: Recorder, digest: dict, terms: list[str]) -> list[dict]:
    """Type into GET search forms to see the requests fired under the page (autocomplete) and where submit lands.
    POST forms are never touched (mapping is read-only)."""
    probes = []
    for form in digest.get("forms", []):
        if form["method"] != "get":
            continue
        # Only SEARCH-like inputs are probed (type=search, or named/labelled search/query/find). Typing into a
        # username or email field and pressing Enter would submit someone's form: mapping stays read-only.
        def searchy(inp):
            text = " ".join(str(inp.get(k) or "") for k in ("name", "id", "placeholder", "aria", "label"))
            return inp["type"] == "search" or re.search(r"(?i)search|query|^q$|find|keyword", text)

        text_inputs = [i for i in form["inputs"] if i["type"] in ("text", "search") and i.get("visible") and searchy(i)]
        if not text_inputs or not terms:
            continue
        inp = text_inputs[0]
        for term in terms:
            probes.append(_probe_one(page, rec, digest, form, inp, term))
        break  # one search form is enough
    return probes


def _probe_one(page, rec, digest, form, inp, term):
    policy = digest.get("_probe_policy")
    try:
        if policy:
            policy.blocked_document = None
        page.goto(digest["url"], wait_until="domcontentloaded", timeout=30000)
        rec.drain()
        if policy:
            policy.probe_origin = digest["url"]
        page.click(inp["sel"], timeout=5000)
        page.wait_for_timeout(600)  # some sites swap the input for a widget on focus; type into whatever has focus
        page.keyboard.type(term, delay=90)
        page.wait_for_timeout(1800)
        typing = rec.drain()
        focused = page.evaluate(r"() => { const a = document.activeElement; return a ? a.tagName.toLowerCase() + (a.id ? '#' + a.id : '') + (a.className && typeof a.className === 'string' ? '.' + a.className.trim().split(/\s+/).join('.') : '') : null; }")
        page.keyboard.press("Enter")
        page.wait_for_load_state("domcontentloaded", timeout=15000)
        page.wait_for_timeout(800)
        landed = page.url
        out = {"form_sel": form["sel"], "input_sel": inp["sel"], "input_name": inp["name"],
               "action": form["action"], "term": term, "focused_after_click": focused, "typing_requests": typing,
               "landed_url": landed, "submit_requests": rec.drain()}
        if policy and (policy.blocked_document or not policy.allowed("GET", landed, True, False)):
            out.pop("landed_url", None)
            out["landing_rejected"] = "outside crawl policy"
        return out
    except Exception as e:
        return {"form_sel": form["sel"], "input_sel": inp["sel"], "term": term, "error": str(e)[:200]}
    finally:
        if policy:
            policy.probe_origin = None


def _origin(url: str):
    try:
        p = urlparse(url)
        port = p.port or (443 if p.scheme.lower() == "https" else 80)
        return p.scheme.lower(), (p.hostname or "").lower(), port
    except (TypeError, ValueError):
        return "", "", 0


def form_action_allowed(page_url: str, action: str | None, allow, deny) -> bool:
    """A GET search-form probe must stay on the same origin and inside crawl policy."""
    target = urldefrag(urljoin(page_url, action or page_url))[0]
    if _origin(target) != _origin(page_url):
        return False
    if urlparse(target).scheme not in ("http", "https"):
        return False
    return bool(allow.search(target)) and not deny.search(target) and not DESTRUCTIVE_FORM_ACTION.search(target)


def form_probe_allowed(page_url: str, action: str | None, allow, deny, robots: "Robots") -> bool:
    if not form_action_allowed(page_url, action, allow, deny):
        return False
    target = urldefrag(urljoin(page_url, action or page_url))[0]
    return robots.allowed(target)


class Robots:
    """robots.txt per host: Disallow rules for discovered links and form probes, and Crawl-delay. Seeds (the task's
    start URL) are always loaded: that is the user's own request, not crawling. RFC 9309: 4xx means no restrictions;
    5xx or a network/timeout failure means the rules are unreachable, so crawling fails closed."""

    def __init__(self, log=print):
        self._by_host: dict[str, RobotFileParser | None] = {}
        self.log = log

    def _get(self, url: str) -> RobotFileParser | None:
        p = urlparse(url)
        host = f"{p.scheme}://{p.netloc}"
        if host not in self._by_host:
            import urllib.error
            import urllib.request
            rp = None
            try:
                req = urllib.request.Request(host + "/robots.txt", headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=10) as r:
                    body = r.read(512 * 1024).decode("utf-8", "replace")
                    rp = RobotFileParser()
                    rp.parse(body.splitlines())
            except urllib.error.HTTPError as e:
                if 400 <= e.code < 500:  # includes 404/410: no robots.txt, so no restrictions
                    rp = RobotFileParser()
                    rp.parse([])
            except Exception:
                rp = None  # unreachable: fail closed
            self._by_host[host] = rp
            if rp is not None and rp.crawl_delay("*"):
                self.log(f"  robots.txt {host}: Crawl-delay {rp.crawl_delay('*')} s")
        return self._by_host[host]

    def allowed(self, url: str) -> bool:
        rp = self._get(url)
        return rp is not None and rp.can_fetch("*", url)

    def delay(self, url: str) -> float:
        rp = self._get(url)
        try:
            return float((rp and rp.crawl_delay("*")) or 0)
        except (TypeError, ValueError):
            return 0.0


def crawl(site: str, cfg: dict, log=print) -> dict:
    allow, deny = re.compile(cfg["allow"]), re.compile(cfg["deny"])
    max_pages, per_shape = cfg["max_pages"], cfg["per_shape"]
    queue = [urldefrag(url)[0] for url in cfg["seeds"]]
    seeds = set(queue)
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
        ctx = None
        try:
            while queue and len(pages) < max_pages:
                if time.perf_counter() - t0 > CRAWL_BUDGET_S and len(pages) >= CRAWL_MIN_PAGES:
                    log(f"  crawl budget {CRAWL_BUDGET_S:.0f} s reached at {len(pages)} pages")
                    break
                # Fresh context per page: session state (e.g. "recently viewed" strips) must not leak into the map.
                if ctx:
                    ctx.close()
                    ctx = None
                ctx = browser.new_context(user_agent=UA, viewport={"width": 1280, "height": 900},
                                          service_workers="block", **ctx_kwargs())
                page = ctx.new_page()
                rec = Recorder(page)
                # Prefer the URL whose shape we've seen least: spreads the crawl over page kinds.
                queue.sort(key=lambda u: shape_n[shape(u)])
                url = queue.pop(0)
                if url in seen_urls or shape_n[shape(url)] >= per_shape:
                    continue
                seen_urls.add(url)
                policy = CrawlRequestPolicy(page, allow, deny, robots, url, seed=url in seeds)
                try:
                    d = visit(page, rec, url)
                except Exception as e:
                    blocked = policy.blocked_document
                    if blocked and cfg.get("signed_in") and LOGIN_URL.search(blocked) and not LOGIN_URL.search(url):
                        raise RuntimeError(f"SIGNED_OUT during signed-in crawl at {blocked} (sign in again, then re-map)") from e
                    log(f"  ! {url}: {str(e)[:120]}")
                    errors.append({"url": url, "error": str(e).splitlines()[0][:200]})
                    continue
                final = urldefrag(d["url"])[0]
                if cfg.get("signed_in") and logged_out(page, requested=url):
                    # Never map signed-out pages under a signed-in key: the sign-in expired or the link logs out.
                    raise RuntimeError(f"SIGNED_OUT during signed-in crawl at {final} (sign in again, then re-map)")
                if not allow.search(final):
                    log(f"  ! {url}: redirected outside allow to {final[:100]}")
                    errors.append({"url": url, "error": f"redirected outside allow to {final[:160]}"})
                    continue
                if final != url and final in seen_urls:
                    continue
                seen_urls.add(final)
                shape_n[d["shape"]] += 1
                pages.append(d)
                log(f"  [{len(pages):>2}] {d['status']} {d['load_s']:>4}s {final[:100]}")
                for g in d["link_groups"]:
                    for h in g["hrefs"]:
                        h = urldefrag(h)[0]
                        if (allow.search(h) and not deny.search(h) and h not in seen_urls and h not in queue
                                and robots.allowed(h)):
                            queue.append(h)
                forms = []
                for f in d.get("forms") or []:
                    if form_probe_allowed(final, f.get("action"), allow, deny, robots):
                        forms.append(f)
                if cfg.get("probe_terms") and not probes and forms:
                    probe_digest = {**d, "forms": forms,
                                    "_probe_policy": policy}
                    probes = probe_forms(page, rec, probe_digest, cfg["probe_terms"])
                    for p in probes:
                        log(f"  probe {p.get('input_sel')}: {len(p.get('typing_requests', []))} requests while typing, landed {p.get('landed_url', p.get('error'))}")
                time.sleep(delay)
            # Where search lands is a page kind too (results page), provided it stays inside crawl policy.
            def reject_landing(pr, reason):
                rejected = pr.pop("landed_url", None)
                if rejected:
                    pr["landing_rejected"] = reason
                return rejected

            for pr in probes:
                u = pr.get("landed_url")
                if not u or u in seen_urls:
                    continue
                if not probe_request_allowed("GET", u, allow, deny, robots):
                    reject_landing(pr, "outside crawl policy")
                    errors.append({"url": u, "error": "probe landing outside crawl policy"})
                    continue
                if ctx:
                    ctx.close()
                ctx = browser.new_context(user_agent=UA, viewport={"width": 1280, "height": 900},
                                          service_workers="block", **ctx_kwargs())
                page = ctx.new_page()
                rec = Recorder(page)
                policy = CrawlRequestPolicy(page, allow, deny, robots, u, landing=True)
                try:
                    d = visit(page, rec, u)
                except Exception as e:
                    if policy.blocked_document:
                        if cfg.get("signed_in") and LOGIN_URL.search(policy.blocked_document) and not LOGIN_URL.search(u):
                            raise RuntimeError(
                                f"SIGNED_OUT during signed-in crawl at {policy.blocked_document} (sign in again, then re-map)"
                            ) from e
                        reject_landing(pr, "redirected outside crawl policy")
                        errors.append({"url": u, "error": f"probe landing blocked: {policy.blocked_document[:160]}"})
                    log(f"  ! probe landing {u}: {str(e)[:80]}")
                    time.sleep(delay)
                    continue
                final = urldefrag(d["url"])[0]
                signed_out = logged_out(page, requested=u)
                if cfg.get("signed_in") and signed_out:
                    raise RuntimeError(f"SIGNED_OUT during signed-in crawl at {final} (sign in again, then re-map)")
                if signed_out:
                    reject_landing(pr, "signed-out redirect")
                    errors.append({"url": u, "error": f"probe landing signed out at {final[:160]}"})
                    time.sleep(delay)
                    continue
                if not probe_request_allowed("GET", final, allow, deny, robots):
                    reason = ("redirected outside allow" if not allow.search(final) else
                              "redirected to denied URL" if deny.search(final) else "redirected outside robots policy")
                    reject_landing(pr, reason)
                    log(f"  ! probe landing {u}: {reason} to {final[:100]}")
                    errors.append({"url": u, "error": f"{reason} to {final[:160]}"})
                    time.sleep(delay)
                    continue
                if final != u and final in seen_urls:
                    time.sleep(delay)
                    continue
                d["via_probe"] = pr["term"]
                pages.append(d)
                seen_urls.add(final)
                log(f"  [probe] {d['status']} {final[:100]}")
                time.sleep(delay)
        finally:
            if ctx:
                with contextlib.suppress(Exception):
                    ctx.close()
            with contextlib.suppress(Exception):
                browser.close()
    return {"site": site, "pages": pages, "probes": probes, "errors": errors, "crawl_s": round(time.perf_counter() - t0, 1)}
