"""First-visit crawl: DOM digests, network traffic under each page, and GET-form probes. No model calls."""
from __future__ import annotations

import contextlib
import ipaddress
import json
import os
import re
import time
from collections import Counter
from pathlib import Path
from urllib.parse import urldefrag, urljoin, urlparse, urlunparse, parse_qsl, unquote
from urllib.robotparser import RobotFileParser

from playwright.sync_api import sync_playwright

from .auth import LOGGED_IN_DENY, LOGIN_URL, ctx_kwargs, logged_out

DIGEST_JS = (Path(__file__).parent / "digest.js").read_text(encoding="utf-8")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"  # browser tier = plain Chrome UA, same as the CU harness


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


def _canonical_url(url: str) -> str:
    try:
        p = urlparse(url)
        return urlunparse((p.scheme.lower(), p.netloc.lower(), p.path or "/", "", p.query, ""))
    except Exception:
        return urldefrag(url)[0]


def _probe_site_key(url: str):
    """Strict probe host for DNS names (www. aside); exact origin for localhost and IPs."""
    try:
        p = urlparse(url)
        host = (p.hostname or "").lower().rstrip(".")
        if not host:
            return ("invalid", urldefrag(url)[0])
        try:
            port = p.port
        except ValueError:
            return ("invalid", urldefrag(url)[0])
        scheme = p.scheme.lower()
        try:
            ipaddress.ip_address(host)
            exact = True
        except ValueError:
            exact = host == "localhost" or host.endswith(".localhost")
        if exact:
            default_port = 443 if scheme == "https" else 80
            return ("origin", scheme, host, port if port is not None else default_port)
        return ("host", host[4:] if host.startswith("www.") else host)
    except Exception:
        return ("invalid", urldefrag(url)[0])


def _same_probe_site(a: str, b: str) -> bool:
    ka, kb = _probe_site_key(a), _probe_site_key(b)
    return ka[0] != "invalid" and ka == kb


def _origin(url: str):
    try:
        p = urlparse(url)
        scheme = p.scheme.lower()
        host = (p.hostname or "").lower()
        if scheme not in ("http", "https") or not host:
            return None
        try:
            port = p.port
        except ValueError:
            return None
        default_port = 443 if scheme == "https" else 80
        return scheme, host, port if port is not None else default_port
    except Exception:
        return None


class _CombinedDeny:
    def __init__(self, *patterns):
        self.patterns = [re.compile(pattern) for pattern in patterns if pattern]

    def search(self, url):
        return any(pattern.search(url) for pattern in self.patterns)


def _policy_rejection_reason(method: str, url: str, allow, deny, robots: "Robots", *, robots_required=True):
    try:
        if method.upper() != "GET":
            return "non-GET document navigation"
        if urlparse(url).scheme not in ("http", "https"):
            return "non-http(s) document navigation"
        if not allow.search(url):
            return "outside allow list"
        if deny.search(url):
            return "deny-listed"
        if robots_required and not robots.allowed(url):
            return "disallowed by robots.txt"
    except Exception as e:
        return f"policy check failed: {str(e)[:80]}"
    return None


def probe_landing_rejection(url: str, page_url: str, allow, deny, robots: "Robots"):
    if not _same_probe_site(url, page_url):
        return "outside probe host"
    return _policy_rejection_reason("GET", url, allow, deny, robots)


class CrawlRequestPolicy:
    """CDP covers main-target and same-origin-frame redirects; popups and cross-origin frames never navigate."""

    DOCUMENT_PATTERNS = [{"urlPattern": "*", "resourceType": "Document", "requestStage": "Request"}]
    PROBE_PATTERNS = DOCUMENT_PATTERNS + [
        {"urlPattern": "*", "resourceType": "XHR", "requestStage": "Request"},
        {"urlPattern": "*", "resourceType": "Fetch", "requestStage": "Request"},
    ]

    def __init__(self, page, allow, deny, robots: "Robots", url: str, *, seed=False, signed_in=False,
                 probe_origin=None):
        self.page = page
        self.allow, self.deny, self.robots = allow, deny, robots
        self.requested_url = urldefrag(url)[0]
        self.navigation_origin = self.requested_url
        self.document_url = self.requested_url
        self.signed_in = signed_in
        self.seed_canonical = _canonical_url(url) if seed else None
        self._seed_exemption_pending = seed
        self.saw_redirect = False
        self.probing = False
        self.probe_origin = urldefrag(probe_origin)[0] if probe_origin else None
        self.blocked_document = None
        self.blocked_documents = []
        self.blocked_main_documents = []
        self.signed_out = False
        self.closed = False
        self.main_frame_id = None
        self.session = page.context.new_cdp_session(page)
        self.session.on("Fetch.requestPaused", self._request)
        self._popup_handler = self._close_popup_page
        self._route_handler = self._route_guard
        try:
            frame_tree = self.session.send("Page.getFrameTree")
            self.main_frame_id = frame_tree["frameTree"]["frame"]["id"]
            self.session.send("Fetch.enable", {"patterns": self.DOCUMENT_PATTERNS})
            page.context.on("page", self._popup_handler)
            page.context.route("**/*", self._route_handler)
        except Exception:
            with contextlib.suppress(Exception):
                page.context.unroute("**/*", self._route_handler)
            with contextlib.suppress(Exception):
                page.context.remove_listener("page", self._popup_handler)
            with contextlib.suppress(Exception):
                self.session.remove_listener("Fetch.requestPaused", self._request)
            with contextlib.suppress(Exception):
                self.session.detach()
            raise

    def _close_popup_page(self, popup) -> None:
        if popup is self.page:
            return
        with contextlib.suppress(Exception):
            popup.close()

    def document_rejection(self, method: str, url: str, redirected: bool, *, main_frame: bool,
                           consume_seed=True):
        if self.probe_origin and not _same_probe_site(url, self.probe_origin):
            return "outside probe host"
        robots_required = True
        if (main_frame and self._seed_exemption_pending and not redirected and method.upper() == "GET"
                and _canonical_url(url) == self.seed_canonical):
            if consume_seed:
                self._seed_exemption_pending = False
            robots_required = False
        return _policy_rejection_reason(method, url, self.allow, self.deny, self.robots,
                                        robots_required=robots_required)

    def document_allowed(self, method: str, url: str, redirected: bool, *, main_frame: bool) -> bool:
        return self.document_rejection(method, url, redirected, main_frame=main_frame) is None

    def final_rejection(self, url: str):
        unredirected_seed = (self.seed_canonical is not None and not self.saw_redirect
                             and not self._seed_exemption_pending and _canonical_url(url) == self.seed_canonical)
        return _policy_rejection_reason("GET", urldefrag(url)[0], self.allow, self.deny, self.robots,
                                        robots_required=not unredirected_seed)

    def _record_blocked(self, url: str, *, main_frame=False) -> None:
        self.blocked_document = url
        self.blocked_documents.append(url)
        if main_frame:
            self.blocked_main_documents.append(url)
        if (main_frame and self.signed_in and LOGIN_URL.search(url) and self.navigation_origin
                and not LOGIN_URL.search(self.navigation_origin)):
            self.signed_out = True

    def _route_guard(self, route) -> None:
        """First-hop guard for targets the page CDP session may not cover through redirect completion."""
        block = False
        blocked_url = None
        try:
            req = route.request
            method = req.method.upper()
            url = urldefrag(req.url or "")[0]
            if req.resource_type in ("xhr", "fetch") and self.probing and method != "GET":
                block = True
            elif req.is_navigation_request():
                try:
                    frame = req.frame
                except Exception:
                    # A popup navigation is issued before its frame exists. Block it before the network; the
                    # context page listener closes the empty target as soon as Chromium exposes it.
                    block = True
                    blocked_url = url
                else:
                    if frame != self.page.main_frame:
                        try:
                            parent = frame.parent_frame
                        except Exception:
                            parent = None
                        parent_url = getattr(parent, "url", "") if parent is not None else ""
                        base_url = parent_url if _origin(parent_url) else self.document_url
                        if parent is None or _origin(url) != _origin(base_url):
                            block = True
                            blocked_url = url
                        else:
                            reason = self.document_rejection(method, url, False, main_frame=False, consume_seed=False)
                            if reason:
                                block = True
                                blocked_url = url
        except Exception:
            block = True
        if blocked_url:
            self._record_blocked(blocked_url, main_frame=False)
        with contextlib.suppress(Exception):
            route.abort() if block else route.continue_()

    def _request(self, event) -> None:
        try:
            self._handle_request(event)
        except Exception:
            req = event.get("request") or {}
            if event.get("resourceType") == "Document":
                self._record_blocked(urldefrag(req.get("url", ""))[0],
                                     main_frame=event.get("frameId") == self.main_frame_id)
            self._fail(event)

    def _handle_request(self, event) -> None:
        req = event.get("request") or {}
        method = (req.get("method") or "").upper()
        url = urldefrag(req.get("url") or "")[0]
        resource_type = event.get("resourceType")
        redirected = bool(event.get("redirectedRequestId"))
        main_frame = event.get("frameId") == self.main_frame_id
        if resource_type == "Document":
            if redirected and main_frame:
                self.saw_redirect = True
            if not main_frame and _origin(url) != _origin(self.document_url):
                allowed = False
            else:
                allowed = self.document_allowed(method, url, redirected, main_frame=main_frame)
        elif self.probing and resource_type in ("XHR", "Fetch"):
            allowed = method == "GET"
        else:
            allowed = True  # the Fetch patterns should not pause subresources; never break page rendering if one does
        if allowed:
            if resource_type == "Document" and main_frame:
                self.document_url = url
                self.navigation_origin = url
            self._continue(event)
            return
        if resource_type == "Document":
            self._record_blocked(url, main_frame=main_frame)
        self._fail(event)

    def _continue(self, event) -> None:
        with contextlib.suppress(Exception):
            self.session.send("Fetch.continueRequest", {"requestId": event["requestId"]})

    def _fail(self, event) -> None:
        with contextlib.suppress(Exception):
            self.session.send("Fetch.failRequest", {"requestId": event["requestId"], "errorReason": "BlockedByClient"})

    def begin_probe(self, page_url: str) -> None:
        self.probe_origin = urldefrag(page_url)[0]
        self.probing = True
        self.session.send("Fetch.enable", {"patterns": self.PROBE_PATTERNS})

    def end_probe(self) -> None:
        self.probing = False
        self.probe_origin = None
        if not self.closed:
            with contextlib.suppress(Exception):
                self.session.send("Fetch.enable", {"patterns": self.DOCUMENT_PATTERNS})

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        with contextlib.suppress(Exception):
            self.page.context.unroute("**/*", self._route_handler)
        with contextlib.suppress(Exception):
            self.page.context.remove_listener("page", self._popup_handler)
        with contextlib.suppress(Exception):
            self.session.send("Fetch.disable")
        with contextlib.suppress(Exception):
            self.session.remove_listener("Fetch.requestPaused", self._request)
        with contextlib.suppress(Exception):
            self.session.detach()


@contextlib.contextmanager
def _probe_guard(page, policy: CrawlRequestPolicy | None, page_url: str):
    if policy is None:
        yield
        return
    policy.begin_probe(page_url)
    try:
        yield
    finally:
        policy.end_probe()


@contextlib.contextmanager
def _crawl_page(browser, allow, deny, robots: "Robots", url: str, *, seed=False, signed_in=False, probe_origin=None):
    """One fresh context per visit; close that context while its request policy is still active."""
    ctx = browser.new_context(user_agent=UA, viewport={"width": 1280, "height": 900},
                              service_workers="block", **ctx_kwargs())
    try:
        page = ctx.new_page()
        rec = Recorder(page)
        policy = CrawlRequestPolicy(page, allow, deny, robots, url, seed=seed, signed_in=signed_in,
                                    probe_origin=probe_origin)
    except Exception:
        with contextlib.suppress(Exception):
            ctx.close()
        raise
    try:
        yield page, rec, policy
    finally:
        with contextlib.suppress(Exception):
            ctx.close()
        policy.close()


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
    policy = digest.get("_probe_policy")
    blocks_before = len(policy.blocked_documents) if policy else 0
    main_blocks_before = len(policy.blocked_main_documents) if policy else 0
    try:
        with _probe_guard(page, policy, digest["url"]):
            page.goto(digest["url"], wait_until="domcontentloaded", timeout=30000)
            rec.drain()
            page.click(inp["sel"], timeout=5000)
            page.wait_for_timeout(600)  # some sites swap the input for a widget on focus; type into whatever has focus
            page.keyboard.type(term, delay=90)
            page.wait_for_timeout(1800)
            typing = rec.drain()
            focused = page.evaluate(r"() => { const a = document.activeElement; return a ? a.tagName.toLowerCase() + (a.id ? '#' + a.id : '') + (a.className && typeof a.className === 'string' ? '.' + a.className.trim().split(/\s+/).join('.') : '') : null; }")
            page.keyboard.press("Enter")
            page.wait_for_load_state("domcontentloaded", timeout=15000)
            page.wait_for_timeout(800)
            landed = urldefrag(page.url)[0]
            out = {"form_sel": form["sel"], "input_sel": inp["sel"], "input_name": inp["name"],
                   "action": form["action"], "term": term, "focused_after_click": focused, "typing_requests": typing,
                   "page_url": digest["url"], "landed_url": landed, "submit_requests": rec.drain()}
            if policy:
                out["blocked_documents"] = list(policy.blocked_documents[blocks_before:])
                reason = probe_landing_rejection(landed, digest["url"], policy.allow, policy.deny, policy.robots)
                if len(policy.blocked_main_documents) > main_blocks_before or reason:
                    out.pop("landed_url", None)
                    out["landing_rejected"] = reason or "blocked document navigation"
            return out
    except Exception as e:
        out = {"form_sel": form["sel"], "input_sel": inp["sel"], "term": term, "page_url": digest["url"],
               "error": str(e)[:200]}
        if policy:
            out["blocked_documents"] = list(policy.blocked_documents[blocks_before:])
        if policy and len(policy.blocked_main_documents) > main_blocks_before:
            out.pop("error", None)
            out["landing_rejected"] = "blocked document navigation"
        return out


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
    allow = re.compile(cfg["allow"])
    deny = _CombinedDeny(cfg["deny"], LOGGED_IN_DENY if cfg.get("signed_in") else None)
    max_pages, per_shape = cfg["max_pages"], cfg["per_shape"]
    queue = [urldefrag(u)[0] for u in cfg["seeds"]]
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

    def signed_out_error(at: str) -> RuntimeError:
        return RuntimeError(f"SIGNED_OUT during signed-in crawl at {at} (sign in again, then re-map)")

    def reject_landing(pr, reason):
        rejected = pr.pop("landed_url", None)
        if rejected:
            pr["landing_rejected"] = reason
        return rejected

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            while queue and len(pages) < max_pages:
                if time.perf_counter() - t0 > CRAWL_BUDGET_S and len(pages) >= CRAWL_MIN_PAGES:
                    log(f"  crawl budget {CRAWL_BUDGET_S:.0f} s reached at {len(pages)} pages")
                    break
                # Prefer the URL whose shape we've seen least: spreads the crawl over page kinds.
                queue.sort(key=lambda u: shape_n[shape(u)])
                url = queue.pop(0)
                if url in seen_urls or shape_n[shape(url)] >= per_shape:
                    continue
                seen_urls.add(url)
                # Fresh context per page: session state (e.g. "recently viewed" strips) must not leak into the map.
                with _crawl_page(browser, allow, deny, robots, url,
                                 seed=url in seeds, signed_in=bool(cfg.get("signed_in"))) as (page, rec, policy):
                    try:
                        d = visit(page, rec, url)
                    except Exception as e:
                        if policy.signed_out:
                            raise signed_out_error(policy.blocked_document or url) from e
                        error = str(e).splitlines()[0][:200]
                        if policy.blocked_document:
                            error = f"blocked document {policy.blocked_document[:160]}: {error}"
                        log(f"  ! {url}: {error[:120]}")
                        errors.append({"url": url, "error": error})
                        continue
                    final = urldefrag(d["url"])[0]
                    if policy.signed_out:
                        raise signed_out_error(policy.blocked_document or final)
                    if cfg.get("signed_in") and logged_out(page, requested=url):
                        # Never map signed-out pages under a signed-in key: the sign-in expired or the link logs out.
                        raise signed_out_error(final)
                    final_reason = policy.final_rejection(final)
                    if final_reason:
                        error = f"{final_reason} at {final[:160]}"
                        log(f"  ! {url}: {error[:120]}")
                        errors.append({"url": url, "error": error})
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
                            if allow.search(h) and not deny.search(h) and h not in seen_urls and h not in queue \
                                    and robots.allowed(h):
                                queue.append(h)
                    forms = []
                    for f in d.get("forms") or []:
                        action = urldefrag(urljoin(final, f.get("action") or final))[0]
                        if probe_landing_rejection(action, final, allow, deny, robots) is None:
                            forms.append(f)
                    if cfg.get("probe_terms") and not probes and forms:
                        probes = probe_forms(page, rec, {**d, "forms": forms, "_probe_policy": policy}, cfg["probe_terms"])
                        if policy.signed_out:
                            raise signed_out_error(policy.blocked_document or final)
                        for p in probes:
                            log(f"  probe {p.get('input_sel')}: {len(p.get('typing_requests', []))} requests while typing, landed {p.get('landed_url', p.get('error', p.get('landing_rejected')))}")
                    time.sleep(delay)
            # Where search lands is a page kind too (results page), provided it stays inside crawl policy.
            for pr in probes:
                u = pr.get("landed_url")
                if not u or u in seen_urls:
                    continue
                page_url = pr.get("page_url") or u
                reason = probe_landing_rejection(u, page_url, allow, deny, robots)
                if reason:
                    reject_landing(pr, reason)
                    errors.append({"url": u, "error": f"probe landing {reason}"})
                    continue
                with _crawl_page(browser, allow, deny, robots, u, signed_in=bool(cfg.get("signed_in")),
                                 probe_origin=page_url) as (page, rec, policy):
                    try:
                        d = visit(page, rec, u)
                    except Exception as e:
                        if policy.signed_out:
                            raise signed_out_error(policy.blocked_document or u) from e
                        if policy.blocked_document:
                            reject_landing(pr, "redirected outside crawl policy")
                            errors.append({"url": u, "error": f"probe landing blocked: {policy.blocked_document[:160]}"})
                        log(f"  ! probe landing {u}: {str(e)[:80]}")
                        continue
                    final = urldefrag(d["url"])[0]
                    if policy.signed_out:
                        raise signed_out_error(policy.blocked_document or final)
                    signed_out = logged_out(page, requested=u)
                    if cfg.get("signed_in") and signed_out:
                        raise signed_out_error(final)
                    if signed_out:
                        reject_landing(pr, "signed-out redirect")
                        errors.append({"url": u, "error": f"probe landing signed out at {final[:160]}"})
                        continue
                    reason = probe_landing_rejection(final, page_url, allow, deny, robots)
                    if reason:
                        reject_landing(pr, reason)
                        log(f"  ! probe landing {u}: {reason} to {final[:100]}")
                        errors.append({"url": u, "error": f"probe landing {reason} at {final[:160]}"})
                        continue
                    if final != u and final in seen_urls:
                        continue
                    d["via_probe"] = pr["term"]
                    pages.append(d)
                    seen_urls.add(final)
                    log(f"  [probe] {d['status']} {final[:100]}")
                    time.sleep(delay)
        finally:
            with contextlib.suppress(Exception):
                browser.close()
    return {"site": site, "pages": pages, "probes": probes, "errors": errors, "crawl_s": round(time.perf_counter() - t0, 1)}
