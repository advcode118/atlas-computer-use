"""First-visit crawl: DOM digests, network traffic under each page, and GET-form probes. No model calls."""
from __future__ import annotations

import inspect
import json
import os
import re
import time
from collections import Counter
from pathlib import Path
from urllib.parse import urljoin, urlparse, parse_qsl, unquote, unquote_plus, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

from playwright.sync_api import sync_playwright

from .auth import ctx_kwargs, logged_out
from .sandbox_proxy import www_apex_twin
from .siteprobe import host_allowed, normalize_allowed_hosts
from .sites import is_plain_text_url, same_host, seed_denied, spa_url_key
from .rt import launch_chromium

DIGEST_JS = (Path(__file__).parent / "digest.js").read_text(encoding="utf-8")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"  # browser tier = plain Chrome UA, same as the CU harness


# A locale / currency path prefix: en, de, en-us, en-usd, pt-BR, zh_CN (not a word like "docs" or "api").
LOCALE = re.compile(r"^[a-z]{2}(?:[-_][A-Za-z]{2,4})?$")
CRAWL_BUDGET_S = float(os.environ.get("ATLAS_CRAWL_BUDGET_S", "60"))  # wall time, then map what we have
CRAWL_MIN_PAGES = 6
BLOCK_TYPES = {"image", "media", "font"}
ROBOTS_REQUEST_MARGIN_S = 0.075
TERMINAL_EXT = re.compile(
    r"\.(?:pdf|zip|tar|gz|tgz|bz2|xz|7z|rar|csv|tsv|xls|xlsx|doc|docx|ppt|pptx|mp3|mp4|avi|mov|iso|dmg|exe|msi)$",
    re.I,
)


def expand_allowed_host_aliases(allowed_hosts) -> tuple[str, ...] | None:
    """Canonical operator envelope plus exact public www./apex twins, never wildcard or subdomain widening."""
    envelope = normalize_allowed_hosts(allowed_hosts)
    if envelope is None:
        return None
    expanded = []
    for entry in envelope:
        if entry not in expanded:
            expanded.append(entry)
        if entry.startswith("*."):
            continue  # a wildcard already covers descendants; it must not gain the apex through aliasing
        try:
            parsed = urlparse("//" + entry)
            port = parsed.port
        except ValueError:
            continue
        host = (parsed.hostname or "").lower().rstrip(".")
        twin = www_apex_twin(host)
        if twin:
            alias = twin + (f":{port}" if port is not None else "")
            if alias not in expanded:
                expanded.append(alias)
    return tuple(sorted(expanded))


def substitute_probe_term(url: str, term: str, slot: str = "query", input_name: str | None = None) -> tuple[str, bool]:
    """Replace a typed probe value only where it is a whole query value or an exact path segment.
    Never substring-replace: a term inside a host, another word, or a longer value is not a slot.
    URL paths decode percent escapes only ('+' is literal there); when the probed input's name is
    known, only that query parameter may become the slot, never another constant parameter."""
    if not term:
        return url, False
    try:
        p = urlsplit(url)
    except ValueError:
        return url, False
    changed = False
    segments = []
    for seg in p.path.split("/"):
        if unquote(seg) == term:
            segments.append("{" + slot + "}")
            changed = True
        else:
            segments.append(seg)
    query_parts = []
    for part in (p.query.split("&") if p.query else []):
        raw_key, sep, raw_value = part.partition("=")
        key_matches = input_name is None or unquote_plus(raw_key) == input_name
        if sep and key_matches and unquote_plus(raw_value) == term:
            query_parts.append(raw_key + "={" + slot + "}")
            changed = True
        else:
            query_parts.append(part)
    if not changed:
        return url, False
    return urlunsplit((p.scheme, p.netloc, "/".join(segments), "&".join(query_parts), p.fragment)), True


def terminal_artifact_url(url: str) -> bool:
    """True for non-HTML file downloads: indexed as metadata, never crawled as pages."""
    try:
        return bool(TERMINAL_EXT.search(urlparse(url).path))
    except ValueError:
        return False


def _header(headers: dict | None, name: str) -> str:
    for k, v in (headers or {}).items():
        if str(k).lower() == name:
            return str(v or "")
    return ""


def html_content_type(ctype: str) -> bool:
    base = (ctype or "").split(";", 1)[0].strip().lower()
    return base in ("text/html", "application/xhtml+xml") or base.endswith("+html")


def plain_text_content_type(ctype: str) -> bool:
    base = (ctype or "").split(";", 1)[0].strip().lower()
    return base == "text/plain"


def readable_document_content_type(ctype: str) -> bool:
    return html_content_type(ctype) or plain_text_content_type(ctype)


def response_is_terminal_artifact(headers: dict | None) -> bool:
    """A document response that is an attachment or explicitly not a readable HTML/text document is a terminal artifact."""
    cd = _header(headers, "content-disposition").lower()
    ctype = _header(headers, "content-type")
    return "attachment" in cd or bool(ctype and not readable_document_content_type(ctype))


def _disposition_filename(disposition: str) -> str:
    if not disposition:
        return ""
    m = re.search(r"(?i)filename\*\s*=\s*(?:UTF-8'')?\"?([^\";]+)", disposition)
    if m:
        return unquote(m.group(1).strip())
    m = re.search(r"(?i)filename\s*=\s*\"?([^\";]+)", disposition)
    return m.group(1).strip() if m else ""


def _artifact_ext(url: str, ctype: str = "", filename: str = "") -> str:
    for candidate in (filename, urlparse(url).path):
        m = TERMINAL_EXT.search(candidate or "")
        if m:
            return m.group(0).lstrip(".").lower()
    return {
        "application/pdf": "pdf", "application/zip": "zip", "text/csv": "csv",
        "application/json": "json", "text/plain": "txt",
    }.get((ctype or "").split(";", 1)[0].strip().lower(), "")


def _human_size(raw: str) -> str:
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return ""
    value, unit = float(n), "B"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            break
        value /= 1024
    return f"{value:.1f} {unit}" if unit != "B" else f"{n} B"


def terminal_artifact_metadata(url: str, headers: dict | None = None, text: str = "") -> dict:
    """Durable metadata for a download/terminal document; never treated as an HTML page."""
    ctype = _header(headers, "content-type")
    disposition = _header(headers, "content-disposition")
    filename = _disposition_filename(disposition)
    fallback = unquote((urlparse(url).path.rsplit("/", 1)[-1] or url)[:80])
    out = {"url": url, "text": (text or filename or fallback)[:80],
           "ext": _artifact_ext(url, ctype, filename)}
    if filename:
        out["filename"] = filename
    if ctype:
        out["content_type"] = ctype.split(";", 1)[0]
    size = _human_size(_header(headers, "content-length"))
    if size:
        out["size"] = size
    date = _header(headers, "last-modified")
    if date:
        out["date"] = date
    return out


def _timeout_ms(cap: int | float, deadline: float | None = None) -> int:
    """A millisecond timeout capped by an absolute monotonic deadline."""
    if deadline is None:
        return int(cap)
    remaining = max(0.0, deadline - time.monotonic()) * 1000
    return max(0, int(min(cap, remaining)))


def _deadline_exhausted(deadline: float | None) -> bool:
    return deadline is not None and time.monotonic() >= deadline


def _notify_navigation_started(callback, url: str) -> None:
    if callback is not None:
        callback(url, time.monotonic())


def _notify_navigation_sent(callback, url: str, response) -> None:
    """The browser may send a page's request well after it was asked to (a second, on a busy machine).
    A site's crawl delay counts from the request it saw, not from when we asked."""
    if callback is None or response is None:
        return
    try:
        timing = response.request.timing
        ago = time.time() - (timing["startTime"] + max(0.0, timing.get("requestStart", 0.0))) / 1000
    except Exception:
        return
    if timing["startTime"] > 0 and 0 <= ago < 120:
        callback(url, time.monotonic() - ago)


def choose_next_page(digest: dict) -> str | None:
    """At most one likely next-page href from a digest's generic pagination hints.

    rel/aria/text next links beat numeric pager links. For a numeric-only pager, prefer the
    smallest number above the current page number when that can be inferred, otherwise "2".
    """
    hints = [h for h in (digest.get("pagination") or []) if isinstance(h, dict) and h.get("href")]
    if not hints:
        return None
    strong = [h for h in hints if h.get("kind") == "next"]
    if strong:
        strong.sort(key=lambda h: (0 if h.get("rel") else 1 if h.get("aria") else 2, len(h.get("text") or "")))
        return strong[0]["href"]
    numeric = []
    for h in hints:
        try:
            numeric.append((int(h.get("text") or ""), h))
        except (TypeError, ValueError):
            pass
    if not numeric:
        return None
    current = 1
    parsed = urlparse(digest.get("url") or "")
    for key, value in parse_qsl(parsed.query):
        if key.lower() in ("page", "p", "pg", "page_num", "pagenum") and value.isdigit():
            current = int(value)
            break
    else:
        numbers = [int(x) for x in re.findall(r"(?:^|/)(?:page|p)/(\d+)(?:/|$)", parsed.path)]
        if numbers:
            current = numbers[-1]
    current_url = (digest.get("url") or "").split("#")[0]
    for n, h in numeric:
        if (h.get("href") or "").split("#")[0] == current_url:
            current = n
            break
    later = sorted(((n, h) for n, h in numeric if n > current), key=lambda x: x[0])
    if later:
        return later[0][1]["href"]
    return None  # forward-only: on the last page never wrap to page 2 or the smallest number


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


class DocumentNavigationGuard:
    """Fail closed before a document navigation or server redirect hop leaves the crawl policy.

    Playwright routing sees initial, JS and meta navigations, but not Chromium's server-side 3xx
    hops. CDP Fetch response-stage interception does see those responses before Chromium follows
    their Location header, so a forbidden redirect target is never requested. Both mechanisms are
    installed together; either may independently fail without weakening the other.
    """

    def __init__(self, page, check, strict: bool = False):
        self.page = page
        self.check = check
        self.blocked_targets = []
        self.route_enabled = False
        self.cdp_enabled = False
        self._cdp_session = None
        errors = []
        try:
            page.route("**/*", self._route)
            self.route_enabled = True
        except Exception as e:  # noqa: BLE001 - strict mode turns installation failure into fail-closed refusal
            errors.append(f"document route interception: {type(e).__name__}: {str(e)[:120]}")
        try:
            session = page.context.new_cdp_session(page)
            session.on("Fetch.requestPaused", self._request_paused)
            session.send("Fetch.enable", {"patterns": [
                {"urlPattern": "*", "resourceType": "Document", "requestStage": "Response"},
            ]})
            self._cdp_session = session
            self.cdp_enabled = True
        except Exception as e:  # noqa: BLE001 - non-strict fake/non-Chromium pages keep the fallback-only arm
            errors.append(f"redirect response interception: {type(e).__name__}: {str(e)[:120]}")
        if strict and errors:
            raise RuntimeError("document navigation guard could not be installed fail-closed: " + "; ".join(errors))

    def _route(self, route):
        request = route.request
        blocked = False
        try:
            if request.is_navigation_request() and request.resource_type == "document":
                try:
                    source = self.page.url
                except Exception:
                    source = None
                blocked = bool(self.check(request.url, "document_navigation", source))
        except Exception:
            try:
                blocked = request.is_navigation_request() and request.resource_type == "document"
            except Exception:
                blocked = True
        if blocked:
            self.blocked_targets.append(request.url)
            try:
                route.abort()
            except Exception:
                pass
            return
        try:
            route.fallback()
        except Exception:
            try:
                route.continue_()
            except Exception:
                pass

    @staticmethod
    def _paused_location(headers) -> str:
        for header in headers or []:
            if str(header.get("name", "")).lower() == "location":
                return str(header.get("value", "")).strip()
        return ""

    def _request_paused(self, params):
        request_id = params.get("requestId")
        if not request_id:
            return
        fail = False
        try:
            status = params.get("responseStatusCode")
            if isinstance(status, int) and 300 <= status < 400:
                location = self._paused_location(params.get("responseHeaders"))
                if location:
                    source = (params.get("request") or {}).get("url") or ""
                    target = urljoin(source, location)
                    fail = bool(self.check(target, "redirect_hop", source))
                    if fail:
                        self.blocked_targets.append(target)
        except Exception:
            fail = True  # a policy checker failure must not become a silent crawl-policy bypass
        try:
            if fail:
                self._cdp_session.send("Fetch.failRequest",
                                       {"requestId": request_id, "errorReason": "BlockedByClient"})
            else:
                self._cdp_session.send("Fetch.continueRequest", {"requestId": request_id})
        except Exception:
            pass


def response_redirect_chain(resp) -> list[str]:
    """Document URLs in redirect order, oldest first, for defense-in-depth post-checks."""
    if resp is None:
        return []
    chain = []
    try:
        request = resp.request
    except Exception:
        return []
    while request is not None:
        try:
            chain.append(request.url)
            request = request.redirected_from
        except Exception:
            break
    chain.reverse()
    return chain



class CrawlRequestAudit:
    """Complete dispatched-request audit for one browser crawl, fail-closed on listener/capture gaps."""

    LIMIT = 5000
    READ_METHODS = {"GET", "HEAD", "OPTIONS"}

    def __init__(self, site_url=""):
        self.site_url = site_url
        self.total_requests = 0
        self.write_requests = 0
        self.requests = []
        self.write_samples = []
        self.truncated = False
        self.error = ""

    @staticmethod
    def _telemetry(url, site_url):
        try:
            from .contract import url_is_third_party_tracker
            return bool(url_is_third_party_tracker(url, site_url))
        except Exception:
            return False

    def attach(self, ctx):
        ctx.on("request", self._on_request)

    def _on_request(self, req):
        try:
            method = str(getattr(req, "method", "") or "").upper()
            url = str(getattr(req, "url", "") or "")
            self.total_requests += 1
            if len(self.requests) < self.LIMIT:
                self.requests.append({"method": method, "url": url})
            else:
                self.truncated = True
            if method and method not in self.READ_METHODS and not self._telemetry(url, self.site_url):
                self.write_requests += 1
                if len(self.write_samples) < 20:
                    self.write_samples.append({"method": method, "url": url})
        except Exception as e:  # noqa: BLE001
            self.error = f"{type(e).__name__}: {str(e)[:120]}"

    def summary(self):
        out = {"complete": not self.truncated and not self.error,
               "total_requests": self.total_requests, "write_requests": self.write_requests,
               "requests": list(self.requests)}
        if self.truncated:
            out["truncated"] = True
        if self.error:
            out["error"] = self.error
        if self.write_samples:
            out["write_samples"] = list(self.write_samples)
        return out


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
                self.documents.append({"method": req.method, "url": resp.url, "status": resp.status,
                                       "ctype": ct.split(";")[0], "headers": dict(resp.headers)})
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


def _terminal_visit_result(rec: Recorder, requested_url: str, document: dict, started: float,
                           redirect_chain: list[str] | None = None) -> dict:
    """Minimal crawl record for a document response that is a download/non-HTML artifact, not a page."""
    url = document.get("url") or requested_url
    headers = document.get("headers") or {}
    ctype = _header(headers, "content-type") or document.get("ctype", "")
    out = {"url": url, "title": "", "lang": "", "skeleton": [], "forms": [], "link_groups": [],
           "headings": [], "item_groups": [], "kv_tables": [], "text_leaves": [], "buttons": [],
           "terminal_artifacts": [], "status": document.get("status"), "requested_url": requested_url,
           "load_s": round(time.perf_counter() - started, 2), "network": rec.drain(),
           "shape": shape(url), "terminal_artifact": terminal_artifact_metadata(url, headers),
           "content_type": ctype.split(";", 1)[0] if ctype else ""}
    if redirect_chain:
        out["_redirect_chain"] = redirect_chain
    return out


def visit(page, rec: Recorder, url: str, settle_ms: int = 4000, deadline: float | None = None,
          navigation_started=None) -> dict:
    t0 = time.perf_counter()
    if _deadline_exhausted(deadline):
        raise TimeoutError("mapping budget exhausted before page load")
    try:
        _notify_navigation_started(navigation_started, url)
        resp = page.goto(url, wait_until="domcontentloaded", timeout=max(1, _timeout_ms(30000, deadline)))
        _notify_navigation_sent(navigation_started, url, resp)
    except Exception:
        # Chromium may raise "Download is starting" for a Content-Disposition navigation. The document response
        # has already been observed by Recorder; keep its metadata instead of treating the download as a page.
        documents = rec.drain_documents()
        terminal = next((d for d in reversed(documents) if response_is_terminal_artifact(d.get("headers"))), None)
        if terminal is not None:
            chain = []
            for document in documents:
                chain.append(document.get("url") or "")
                if document is terminal:
                    break
            return _terminal_visit_result(rec, url, terminal, t0, chain)
        raise
    headers = dict(resp.headers) if resp else {}
    if resp and response_is_terminal_artifact(headers):
        document = {"method": resp.request.method, "url": resp.url, "status": resp.status, "headers": headers,
                    "ctype": _header(headers, "content-type").split(";", 1)[0]}
        return _terminal_visit_result(rec, url, document, t0, response_redirect_chain(resp))
    try:
        page.wait_for_load_state("networkidle", timeout=max(1, _timeout_ms(settle_ms, deadline)))
    except Exception:
        pass
    d = page.evaluate(DIGEST_JS)
    d["status"] = resp.status if resp else None
    ctype = _header(headers, "content-type")
    if ctype:
        d["content_type"] = ctype.split(";", 1)[0]
    d["requested_url"] = url
    d["load_s"] = round(time.perf_counter() - t0, 2)
    d["network"] = rec.drain()
    d["shape"] = shape(d["url"])
    d["_redirect_chain"] = response_redirect_chain(resp)
    return d


def probe_forms(page, rec: Recorder, digest: dict, terms: list[str],
                typing_wait_ms: int = 1800, submit_wait_ms: int = 800,
                focus_wait_ms: int = 600, typing_delay_ms: int = 90,
                before_navigate=None, after_navigate=None, deadline: float | None = None,
                action_allowed=None, landing_allowed=None, navigation_started=None) -> list[dict]:
    """Type into GET search forms to see the requests fired under the page (autocomplete) and where submit lands.
    POST forms are never touched (mapping is read-only)."""
    probes = []
    for form in digest.get("forms", []):
        if (form.get("method") or "get").lower() != "get":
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
            if _deadline_exhausted(deadline):
                break
            probe = _probe_one(page, rec, digest, form, inp, term,
                               typing_wait_ms=typing_wait_ms, submit_wait_ms=submit_wait_ms,
                               focus_wait_ms=focus_wait_ms, typing_delay_ms=typing_delay_ms,
                               before_navigate=before_navigate, after_navigate=after_navigate,
                               deadline=deadline, action_allowed=action_allowed,
                               landing_allowed=landing_allowed, navigation_started=navigation_started)
            if probe is None:
                break
            probes.append(probe)
            if probe.get("truncated") == "budget":
                break
        break  # one search form is enough
    return probes


def _final_document(documents: list[dict], landed_url: str) -> dict:
    if not documents:
        return {}
    if landed_url:
        wanted = landed_url.split("#", 1)[0]
        exact = [d for d in documents if (d.get("url") or "").split("#", 1)[0] == wanted]
        if exact:
            return exact[-1]
    return documents[-1]


def _open_page_url_key(url: str) -> str:
    """Comparison key for deciding whether the already-open page is the digest's page."""
    try:
        p = urlparse(canonical_url(url))
    except ValueError:
        return canonical_url(url)
    scheme = p.scheme.lower()
    netloc = p.netloc.lower()
    try:
        port = p.port
    except ValueError:
        port = None
    if port is not None and port == {"http": 80, "https": 443}.get(scheme):
        suffix = f":{port}"
        if netloc.endswith(suffix):
            netloc = netloc[:-len(suffix)]
    return p._replace(scheme=scheme, netloc=netloc, path=p.path or "/").geturl()


def _digest_open_landing(page, landed_url: str, status, ctype: str, network: list[dict], submit_started: float):
    """Digest the already-open same-host GET landing, reusing the evidence captured during submit."""
    try:
        d = page.evaluate(DIGEST_JS)
    except Exception:
        return None
    if (not isinstance(d, dict) or not d.get("url")
            or _open_page_url_key(d["url"]) != _open_page_url_key(landed_url)):
        return None
    d["status"] = status
    if ctype:
        d["content_type"] = ctype.split(";", 1)[0]
    d["requested_url"] = landed_url
    d["load_s"] = round(max(0.0, time.perf_counter() - submit_started), 2)
    d["network"] = list(network or [])
    d["shape"] = shape(d["url"])
    return d


def _probe_one(page, rec, digest, form, inp, term, typing_wait_ms: int = 1800,
                submit_wait_ms: int = 800, focus_wait_ms: int = 600, typing_delay_ms: int = 90,
                before_navigate=None, after_navigate=None,
                deadline: float | None = None, action_allowed=None, landing_allowed=None,
                navigation_started=None):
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

    def cap(ms):
        return max(0, _timeout_ms(ms, deadline))

    def wait(ms):
        ms = cap(ms)
        if ms > 0:
            page.wait_for_timeout(ms)

    def base_probe():
        return {"form_sel": form["sel"], "input_sel": inp["sel"], "input_name": inp.get("name", ""),
                "source_page": digest.get("url", ""), "form_action": form.get("action", ""),
                "action": form.get("action", ""), "term": term}

    source_url = digest.get("url") or ""
    submit_url = urljoin(source_url, form.get("action") or source_url)
    if ((form.get("method") or "get").lower() != "get" or not same_host(submit_url, source_url)
            or (action_allowed is not None and not action_allowed(submit_url))):
        return None
    try:
        current_url = page.url
    except Exception:
        current_url = ""
    reload_needed = _open_page_url_key(current_url) != _open_page_url_key(source_url)
    if _deadline_exhausted(deadline) or (reload_needed and not allowed(source_url)):
        return None
    try:
        if reload_needed:
            try:
                _notify_navigation_started(navigation_started, source_url)
                sent = page.goto(digest["url"], wait_until="domcontentloaded", timeout=max(1, cap(30000)))
                _notify_navigation_sent(navigation_started, source_url, sent)
            finally:
                finish_navigation(source_url)
        rec.drain()
        rec.drain_documents()
        page.click(inp["sel"], timeout=max(1, cap(5000)))
        wait(focus_wait_ms)  # some sites swap the input for a widget on focus; type into whatever has focus
        page.keyboard.type(term, delay=max(0, typing_delay_ms))
        wait(typing_wait_ms)
        typing = rec.drain()
        typing_documents = rec.drain_documents()
        focused = page.evaluate(r"() => { const a = document.activeElement; return a ? a.tagName.toLowerCase() + (a.id ? '#' + a.id : '') + (a.className && typeof a.className === 'string' ? '.' + a.className.trim().split(/\s+/).join('.') : '') : null; }")
        if _deadline_exhausted(deadline):
            return {**base_probe(), "focused_after_click": focused, "typing_requests": typing,
                    "typing_documents": typing_documents, "submit_requests": [], "submit_documents": [],
                    "document_requests": typing_documents, "truncated": "budget"}
        if not allowed(submit_url):
            return None
        try:
            load_timeout = cap(15000)
            if hasattr(page, "expect_navigation") and load_timeout > 0:
                pressed = False
                try:
                    with page.expect_navigation(wait_until="domcontentloaded", timeout=max(1, load_timeout)):
                        _notify_navigation_started(navigation_started, submit_url)
                        page.keyboard.press("Enter")
                        pressed = True
                except Exception:
                    if not pressed:
                        raise
            else:
                _notify_navigation_started(navigation_started, submit_url)
                page.keyboard.press("Enter")
                if load_timeout > 0:
                    page.wait_for_load_state("domcontentloaded", timeout=max(1, load_timeout))
            wait(submit_wait_ms)
        finally:
            finish_navigation(submit_url)
        submit = rec.drain()
        submit_documents = rec.drain_documents()
        try:
            landed_url = page.url
        except Exception:
            landed_url = ""
        landing_doc = _final_document(submit_documents, landed_url)
        if not landed_url:
            landed_url = landing_doc.get("url", "")
        landing_headers = landing_doc.get("headers") or {}
        landing_ctype = (landing_doc.get("ctype") or _header(landing_headers, "content-type").split(";", 1)[0])
        landing_status = landing_doc.get("status")
        landing_method = landing_doc.get("method")
        landing_same_host = bool(landed_url and same_host(landed_url, source_url))
        landing_html = bool(landing_ctype and html_content_type(landing_ctype))
        landing_robots = landing_allowed(landed_url) if landing_allowed is not None and landed_url else None
        landing_ok = bool(landing_method == "GET" and isinstance(landing_status, int)
                          and 200 <= landing_status < 300 and landing_same_host and landing_html
                          and landing_robots is not False)
        out = {**base_probe(), "focused_after_click": focused, "typing_requests": typing,
               "typing_documents": typing_documents, "landed_url": landed_url, "submit_requests": submit,
               "submit_documents": submit_documents, "document_requests": typing_documents + submit_documents,
               "landing_status": landing_status, "landing_method": landing_method,
               "landing_content_type": landing_ctype, "landing_same_host": landing_same_host,
               "landing_in_scope": landing_same_host, "landing_html": landing_html,
               "landing_robots_allowed": landing_robots, "landing_ok": landing_ok}
        if _deadline_exhausted(deadline):
            out["truncated"] = "budget"
        return out
    except Exception as e:
        return {"form_sel": form["sel"], "input_sel": inp["sel"], "input_name": inp.get("name", ""),
                "source_page": digest.get("url", ""),
                "form_action": form.get("action", ""), "term": term, "error": str(e)[:200]}


class Robots:
    """robots.txt per host: Disallow rules for appended seeds, discovered links and form probes, and Crawl-delay.
    The first seed (the task's own start URL) is always loaded; an unreadable robots.txt allows all."""

    def __init__(self, log=print, deadline: float | None = None, allowed_hosts: tuple[str, ...] | None = None):
        self._by_host: dict[str, RobotFileParser | None] = {}
        self.log = log
        self.deadline = deadline
        self.allowed_hosts = allowed_hosts

    def _get(self, url: str) -> RobotFileParser | None:
        p = urlparse(url)
        host = f"{p.scheme}://{p.netloc}"
        if host not in self._by_host:
            import urllib.request
            rp = RobotFileParser()
            try:
                if _deadline_exhausted(self.deadline):
                    raise TimeoutError("mapping budget exhausted before robots.txt fetch")
                req = urllib.request.Request(host + "/robots.txt", headers={"User-Agent": UA})
                timeout = max(0.1, min(10.0, (self.deadline - time.monotonic()) if self.deadline is not None else 10.0))
                if self.allowed_hosts is None:
                    with urllib.request.urlopen(req, timeout=timeout) as r:
                        rp.parse(r.read().decode("utf-8", "replace").splitlines())
                else:
                    allowed_hosts = self.allowed_hosts

                    class EnvelopeRedirectHandler(urllib.request.HTTPRedirectHandler):
                        def redirect_request(self, req, fp, code, msg, headers, newurl):
                            if not host_allowed(newurl, allowed_hosts):
                                raise ValueError("robots.txt redirect target is outside the operator allowed host scope")
                            return super().redirect_request(req, fp, code, msg, headers, newurl)

                        http_error_308 = urllib.request.HTTPRedirectHandler.http_error_302

                    opener = urllib.request.build_opener(EnvelopeRedirectHandler())
                    with opener.open(req, timeout=timeout) as r:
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


def crawl(site: str, cfg: dict, log=print, anonymous: bool = False, deadline: float | None = None,
          allowed_hosts: tuple[str, ...] | None = None) -> dict:
    allow, deny = re.compile(cfg["allow"]), re.compile(cfg["deny"])
    max_pages, per_shape = cfg["max_pages"], cfg["per_shape"]
    crawl_budget_s = float(cfg.get("crawl_budget_s", CRAWL_BUDGET_S))
    min_pages = int(cfg.get("min_pages", CRAWL_MIN_PAGES))
    settle_ms = int(cfg.get("settle_ms", 4000))
    block_media = bool(cfg.get("block_media", False))
    probe_typing_wait_ms = int(cfg.get("probe_typing_wait_ms", 1800))
    probe_submit_wait_ms = int(cfg.get("probe_submit_wait_ms", 800))
    probe_focus_wait_ms = int(cfg.get("probe_focus_wait_ms", 600))
    probe_typing_delay_ms = int(cfg.get("probe_typing_delay_ms", 90))
    envelope = normalize_allowed_hosts(allowed_hosts if allowed_hosts is not None else cfg.get("allowed_hosts"))
    strict_envelope = envelope is not None
    queue = [canonical_url(u) for u in cfg["seeds"]]
    root_seed = queue[0] if queue else None
    root_url = cfg.get("base_url") or root_seed or ""
    t0 = time.perf_counter()
    crawl_deadline = time.monotonic() + crawl_budget_s
    supplied_deadline = deadline
    for key in ("deadline", "mapping_deadline"):
        value = cfg.get(key)
        if isinstance(value, (int, float)):
            supplied_deadline = float(value) if supplied_deadline is None else min(float(supplied_deadline), float(value))
    end_deadline = min(crawl_deadline, supplied_deadline) if supplied_deadline is not None else crawl_deadline
    robots = Robots(log, deadline=end_deadline, allowed_hosts=envelope)
    configured_delay = float(cfg.get("delay_s", 1.0))
    seen_urls, shape_n = set(), Counter()
    errors: list[dict] = []  # pages that failed to load (kept so "no map" can say why)
    pages, probes = [], []
    terminal_artifacts: list[dict] = []
    artifact_keys = set()
    blocks: list[dict] = []
    block_keys = set()
    budget_cut = False
    priority_next = None
    next_allowed_by_origin: dict[str, float] = {}
    delays_by_origin: dict[str, float] = {}
    last_navigation_by_origin: dict[str, float] = {}
    last_navigation_at = None
    current_navigation_start = None
    request_audit = CrawlRequestAudit(root_url)

    def _budget_left():
        return max(0.0, end_deadline - time.monotonic())

    def _mark_budget_cut():
        nonlocal budget_cut
        budget_cut = True

    def _record_block(kind: str, url: str, stage: str, evidence: str) -> None:
        key = (kind, url, stage)
        if key in block_keys or len(blocks) >= 200:
            return
        block_keys.add(key)
        blocks.append({"kind": kind, "url": url, "stage": stage, "evidence": evidence})

    def _outside_operator_envelope(url: str) -> bool:
        return strict_envelope and not host_allowed(url, envelope)

    if strict_envelope:
        scoped_queue = []
        for seed_url in queue:
            if host_allowed(seed_url, envelope):
                scoped_queue.append(seed_url)
            else:
                _record_block("outside_operator_host_scope", seed_url, "crawl_seed",
                              "seed host is outside the operator allowed host scope")
        queue[:] = scoped_queue

    seed_robot_delay = max((robots.delay(u) for u in queue), default=0.0)
    if seed_robot_delay > 2:  # honour Crawl-delay; keep the crawl to about 5 minutes by mapping fewer pages
        max_pages = min(max_pages, max(min_pages, int(300 / seed_robot_delay)))
        log(f"  crawl-delay {seed_robot_delay:.0f} s: max {max_pages} pages")

    def _record_artifact(artifact: dict, source: str | None = None) -> None:
        if not isinstance(artifact, dict) or not artifact.get("url"):
            return
        key = canonical_url(artifact["url"])
        if key in artifact_keys or len(terminal_artifacts) >= 500:
            return
        artifact_keys.add(key)
        item = dict(artifact)
        if "ext" not in item and item.get("extension"):
            item["ext"] = item.get("extension")
        item.pop("extension", None)
        if source:
            item.setdefault("source", source)
        terminal_artifacts.append(item)

    def _in_crawl_scope(url: str) -> bool:
        return bool(url and not _outside_operator_envelope(url) and same_host(url, root_url or url)
                    and allow.search(url) and not deny.search(url))

    def _probe_action_allowed(action: str) -> bool:
        if action and _outside_operator_envelope(action):
            _record_block("outside_operator_host_scope", action, "form_probe",
                          "form action host is outside the operator allowed host scope")
            return False
        if not action or not same_host(action, root_url or action):
            _record_block("offsite_form_action", action, "form_probe", "form action is off the crawl site")
            return False
        if not allow.search(action) or deny.search(action):
            _record_block("out_of_scope_form_action", action, "form_probe",
                          "form action is outside the crawl allow/deny scope")
            return False
        if not robots.allowed(action):
            _record_block("robots_disallowed", action, "form_probe", "robots.txt disallow rule")
            return False
        return True

    def _probe_landing_allowed(url: str) -> bool:
        if url and _outside_operator_envelope(url):
            _record_block("outside_operator_host_scope", url, "probe_landing",
                          "probe landing host is outside the operator allowed host scope")
            return False
        if not url or not same_host(url, root_url or url):
            _record_block("offsite_probe_landing", url, "probe_landing", "probe landing is off the crawl site")
            return False
        if not allow.search(url) or deny.search(url):
            _record_block("out_of_scope_probe_landing", url, "probe_landing",
                          "probe landing is outside the crawl allow/deny scope")
            return False
        if not robots.allowed(url):
            _record_block("robots_disallowed", url, "probe_landing", "robots.txt disallow rule")
            return False
        return True

    explicit_seeds = set(queue)

    def _navigation_policy_block(target: str, require_robots: bool = True,
                                 require_host: bool = True,
                                 host_reference: str | None = None) -> tuple[str, str] | None:
        """Host, allow/deny and robots policy for one document navigation target or redirect hop."""
        reference = host_reference or root_url or target
        if target and _outside_operator_envelope(target):
            return "outside_operator_host_scope", "target host is outside the operator allowed host scope"
        if not target or (require_host and not same_host(target, reference)):
            return "offsite_redirect", "redirect target is off the crawl site"
        target_key = canonical_url(target)
        ref_key = canonical_url(reference) if reference else ""
        explicit_txt = (target_key in explicit_seeds
                        or (ref_key in explicit_seeds and is_plain_text_url(reference)))
        denied = seed_denied(cfg, target) if explicit_txt else bool(deny.search(target))
        if not allow.search(target) or denied:
            return "out_of_scope_redirect", "redirect target is outside the crawl allow/deny scope"
        if require_robots and not robots.allowed(target):
            return "robots_disallowed", "robots.txt disallow rule"
        return None

    def _recorded_navigation_block(target: str, stage: str, require_robots: bool = True,
                                   require_host: bool = True,
                                   host_reference: str | None = None) -> tuple[str, str] | None:
        block = _navigation_policy_block(target, require_robots=require_robots, require_host=require_host,
                                         host_reference=host_reference)
        if block:
            kind, evidence = block
            _record_block(kind, target, stage, evidence)
        return block

    root_seed_key = canonical_url(root_seed or "")
    explicit_navigation_targets = set()

    def _guard_navigation(target: str, stage: str, source: str | None = None) -> bool:
        # Queued crawl URLs define their scope through allow/deny and robots; in-page navigations and
        # redirect hops additionally may not leave the host they navigated from. The explicit first
        # seed keeps the established direct-task robots exception, while later navigations are checked.
        target_key = canonical_url(target)
        explicit = target_key in explicit_navigation_targets
        initial_document = stage == "document_navigation" and (not source or source.startswith("about:"))
        require_robots = stage == "redirect_hop" or not (initial_document and target_key == root_seed_key)
        reference = source if source and not source.startswith("about:") else root_url
        return _recorded_navigation_block(target, stage, require_robots=require_robots,
                                          require_host=stage == "redirect_hop" or not explicit,
                                          host_reference=reference) is not None

    def _redirected_final_block(final: str, requested: str, hops: list[str] | None = None) -> tuple[str, str, str] | None:
        """Post-load check of the final URL and every redirect hop, as defense in depth."""
        seen_hops = set()
        for hop in hops or []:
            if not hop or hop == requested or hop in seen_hops:
                continue
            seen_hops.add(hop)
            block = _navigation_policy_block(hop, require_robots=True, host_reference=requested)
            if block and hop != final:
                kind, evidence = block
                return kind, hop, "intermediate redirect hop: " + evidence
        block = _navigation_policy_block(final, require_robots=final != requested,
                                         host_reference=requested)
        if block:
            kind, evidence = block
            return kind, final, evidence
        return None

    def _delay_for(url):
        origin = _origin(url)
        robot_delay = robots.delay(url)
        delays_by_origin[origin] = robot_delay
        return origin, robot_delay, max(configured_delay, robot_delay)

    def _respect_delay(url, budget_left):
        origin, _, origin_delay = _delay_for(url)
        if origin_delay <= 0:
            return budget_left > 0
        wait_s = next_allowed_by_origin.get(origin, 0.0) - time.monotonic()
        if wait_s <= 0:
            return budget_left > 0
        while wait_s > 0:
            if wait_s > budget_left:
                # Never shorten robots.txt or configured crawl-delay: skip the navigation instead.
                _mark_budget_cut()
                return False
            time.sleep(wait_s)
            budget_left = _budget_left()
            wait_s = next_allowed_by_origin.get(origin, 0.0) - time.monotonic()
        if _budget_left() <= 0:
            _mark_budget_cut()
            return False
        return True

    def _note_navigation_start(url, at):
        nonlocal current_navigation_start
        current_navigation_start = float(at)

    def _mark_navigation(url, at: float | None = None):
        nonlocal last_navigation_at
        origin, robot_delay, origin_delay = _delay_for(url)
        if at is None:
            at = current_navigation_start if current_navigation_start is not None else time.monotonic()
        last_navigation_at = at
        last_navigation_by_origin[origin] = at
        if origin_delay > 0:
            request_margin = ROBOTS_REQUEST_MARGIN_S if robot_delay > 0 else 0.0
            next_allowed_by_origin[origin] = at + origin_delay + request_margin

    def before_navigate(url):
        if _budget_left() <= 0:
            _mark_budget_cut()
            return False
        return _respect_delay(url, _budget_left())

    def visit_throttled(page, rec, url):
        if not before_navigate(url):
            return None
        explicit_navigation_targets.add(canonical_url(url))
        d = None
        navigation_starts = []
        fallback_start = time.monotonic()

        def note_start(started_url, at):
            _note_navigation_start(started_url, at)
            navigation_starts.append(float(at))

        guard = navigation_guards[-1] if navigation_guards else None
        if guard is not None:
            guard.blocked_targets.clear()
        try:
            try:
                d = visit(page, rec, url, **_accepted_kwargs(visit, {"settle_ms": settle_ms, "deadline": end_deadline,
                                                                      "navigation_started": note_start}))
                if d is not None and guard is not None and guard.blocked_targets:
                    d["_navigation_blocked"] = True
                return d
            except TimeoutError as e:
                if "budget" not in str(e).lower():
                    raise
                _mark_budget_cut()
                return None
            except Exception:
                if guard is not None and guard.blocked_targets:
                    return {"url": url, "_navigation_blocked": True}
                raise
        finally:
            started_at = navigation_starts[-1] if navigation_starts else fallback_start
            _mark_navigation(url, at=started_at)
            final_url = (d or {}).get("url")
            if final_url and _origin(final_url) != _origin(url):
                _mark_navigation(final_url, at=started_at)

    def _navigation_guard(page):
        if strict_envelope:
            return DocumentNavigationGuard(page, _guard_navigation, strict=True)
        return DocumentNavigationGuard(page, _guard_navigation)

    with sync_playwright() as pw:
        browser = launch_chromium(pw)
        ctx = page = None
        navigation_guards = []

        def new_context():
            c = browser.new_context(user_agent=UA, viewport={"width": 1280, "height": 900},
                                    **ctx_kwargs(anonymous=anonymous))
            if block_media:
                install_block_media(c)
            request_audit.attach(c)
            return c

        while queue and len(pages) < max_pages:
            if _budget_left() <= 0:
                _mark_budget_cut()
                log(f"  crawl budget reached at {len(pages)} pages")
                break
            # Fresh context per page: session state (e.g. "recently viewed" strips) must not leak into the map.
            if ctx:
                ctx.close()
            ctx = new_context()
            page = ctx.new_page()
            navigation_guards.append(_navigation_guard(page))
            rec = Recorder(page)
            # Prefer the single next-page candidate, then the URL whose shape we've seen least.
            queue.sort(key=lambda u: (0 if priority_next and u == priority_next else 1, shape_n[shape(u)]))
            url = canonical_url(queue.pop(0))
            if priority_next == url:
                priority_next = None
            if url != root_seed and not robots.allowed(url):
                log(f"  robots.txt disallows seed {url[:100]}; skipped")
                _record_block("robots_disallowed", url, "crawl_seed", "robots.txt disallow rule")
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
                if budget_cut:
                    log(f"  crawl budget is exhausted before {url[:100]}; skipped")
                else:
                    log(f"  crawl-delay {_delay_for(url)[2]:.0f} s would exceed the budget; skipped")
                continue
            if d.pop("_navigation_blocked", False):
                continue
            final = canonical_url(d["url"])
            redirect_hops = d.pop("_redirect_chain", [])
            final_block = _redirected_final_block(final, url, redirect_hops)
            if final_block:
                kind, blocked_url, evidence = final_block
                _record_block(kind, blocked_url, "redirected_final_url", evidence)
                continue
            if cfg.get("signed_in") and logged_out(page, requested=url):
                # Never map signed-out pages under a signed-in key: the sign-in expired or the link logs out.
                raise RuntimeError(f"SIGNED_OUT during signed-in crawl at {final} (sign in again, then re-map)")
            if d.get("terminal_artifact"):
                _record_artifact(d["terminal_artifact"], source=url)
                log(f"  [artifact] {d['status']} {final[:100]} ({d.get('content_type') or 'non-html'})")
                continue
            if final != url and final in seen_urls:
                continue
            seen_urls.add(final)
            shape_n[d["shape"]] += 1
            pages.append(d)
            for artifact in d.get("terminal_artifacts") or []:
                _record_artifact(artifact, source=final)
            log(f"  [{len(pages):>2}] {d['status']} {d['load_s']:>4}s {final[:100]}")
            candidate_next = choose_next_page(d)
            candidate_next = canonical_url(candidate_next) if candidate_next else None
            page_artifact_urls = {canonical_url(a.get("url", "")) for a in (d.get("terminal_artifacts") or []) if a.get("url")}
            for g in d["link_groups"]:
                downloads = g.get("downloads") or []
                for hi, h in enumerate(g["hrefs"]):
                    h = canonical_url(h)
                    if not allow.search(h) or deny.search(h):
                        continue
                    if _outside_operator_envelope(h):
                        _record_block("outside_operator_host_scope", h, "discovered_link",
                                      "discovered link host is outside the operator allowed host scope")
                        continue
                    if hi < len(downloads) and downloads[hi]:
                        continue  # an explicit <a download> is metadata, never a crawlable HTML page
                    if h in page_artifact_urls:
                        continue
                    if not robots.allowed(h):
                        _record_block("robots_disallowed", h, "discovered_link", "robots.txt disallow rule")
                        continue
                    if terminal_artifact_url(h):
                        continue  # digest.terminal_artifacts has the metadata; do not download it as a page
                    if h not in seen_urls and h not in queue:
                        queue.append(h)
                    if candidate_next == h and priority_next is None and h not in seen_urls:
                        priority_next = h
            forms = []
            for f in d.get("forms") or []:
                if (f.get("method") or "get").lower() != "get":
                    continue
                action = urljoin(final, f.get("action") or final)
                if not same_host(action, root_url or final):
                    _record_block("offsite_form_action", action, "form_probe", "form action is off the crawl site")
                    continue
                if _probe_action_allowed(action):
                    forms.append(f)
            probe_budget_open = _budget_left() > 0 and (time.perf_counter() - t0 < crawl_budget_s * 0.75 or min_pages > 1)
            if cfg.get("probe_terms") and not probes and forms and probe_budget_open:
                probe_kwargs = _accepted_kwargs(probe_forms, {"typing_wait_ms": probe_typing_wait_ms,
                                                              "submit_wait_ms": probe_submit_wait_ms,
                                                              "focus_wait_ms": probe_focus_wait_ms,
                                                              "typing_delay_ms": probe_typing_delay_ms,
                                                              "before_navigate": before_navigate,
                                                              "after_navigate": _mark_navigation,
                                                              "deadline": end_deadline,
                                                              "action_allowed": _probe_action_allowed,
                                                              "landing_allowed": _probe_landing_allowed,
                                                              "navigation_started": _note_navigation_start})
                probes = probe_forms(page, rec, {**d, "forms": forms}, cfg["probe_terms"], **probe_kwargs)
                for pr in probes:
                    if pr.get("landed_url") and not _in_crawl_scope(pr["landed_url"]):
                        pr["landing_in_scope"] = False
                if any(p.get("truncated") == "budget" for p in probes):
                    _mark_budget_cut()
                for p in probes:
                    log(f"  probe {p.get('input_sel')}: {len(p.get('typing_requests', []))} requests while typing, landed {p.get('landed_url', p.get('error'))}")
            budget_reached = _budget_left() <= 0
            if budget_reached:
                _mark_budget_cut()
            if len(pages) >= max_pages or not queue or budget_reached:
                if budget_reached:
                    log(f"  crawl budget reached at {len(pages)} pages")
                break
            pending_waits = []
            for next_url in queue:
                if next_url in seen_urls or shape_n[shape(next_url)] >= per_shape:
                    continue
                next_origin, _, _ = _delay_for(next_url)
                pending_waits.append(max(0.0, next_allowed_by_origin.get(next_origin, 0.0) - time.monotonic()))
            if pending_waits and min(pending_waits) > _budget_left():
                _mark_budget_cut()
                log(f"  crawl-delay would exceed the crawl budget; stopping after {len(pages)} page(s)")
                break
        # Where search lands is a page kind too (a results page). The session landing is only a hint:
        # a fresh context must load the same URL before it can become a reusable direct GET template.
        for pr in probes:
            pr.pop("_landing_digest", None)
            pr.pop("result_url_template", None)
            u = canonical_url(pr.get("landed_url") or "")
            if not u or not same_host(u, root_url):
                continue
            pr["landing_ok"] = False
            if not _in_crawl_scope(u):
                _record_block("out_of_scope_probe_landing", u, "probe_landing",
                              "probe landing is outside the crawl allow/deny scope")
                pr["landing_in_scope"] = False
                continue
            if not robots.allowed(u):
                _record_block("robots_disallowed", u, "probe_landing", "robots.txt disallow rule")
                pr["landing_robots_allowed"] = False
                continue
            existing = next((pg for pg in pages if canonical_url(pg.get("url") or "") == u), None)
            if existing is None and u in seen_urls:
                continue  # the earlier cold visit did not produce an in-scope page; never reuse session evidence
            if existing is None and _budget_left() <= 0:
                _mark_budget_cut()
                log("  crawl budget reached before a probe landing; skipped")
                break
            try:
                append_page = existing is None
                if existing is not None:
                    d = existing
                else:
                    if ctx:
                        ctx.close()
                    ctx = new_context()
                    page = ctx.new_page()
                    navigation_guards.append(_navigation_guard(page))
                    rec = Recorder(page)
                    d = visit_throttled(page, rec, u)
                    if d is None:
                        log(f"  crawl delay {_delay_for(u)[2]:.0f} s would exceed the budget before a probe landing; skipped")
                        break
                    if d.pop("_navigation_blocked", False):
                        continue
                    seen_urls.add(u)
                final = canonical_url(d.get("url") or u)
                redirect_hops = d.pop("_redirect_chain", [])
                final_block = _redirected_final_block(final, u, redirect_hops)
                if final_block:
                    kind, blocked_url, evidence = final_block
                    _record_block(kind, blocked_url, "probe_landing", evidence)
                    pr["landing_in_scope"] = _in_crawl_scope(final)
                    pr["landing_robots_allowed"] = False
                    continue
                if d.get("terminal_artifact"):
                    _record_artifact(d["terminal_artifact"], source=u)
                    pr["landing_html"] = False
                    pr["landing_in_scope"] = _in_crawl_scope(final)
                    log(f"  [probe artifact] {d['status']} {u[:100]}")
                    continue
                ctype = d.get("content_type") or ""
                probe_html = bool(ctype and html_content_type(ctype))
                probe_same_host = same_host(final, root_url or u)
                probe_in_scope = _in_crawl_scope(final)
                probe_robots = robots.allowed(final)
                status = d.get("status")
                template, substituted = substitute_probe_term(final, pr.get("term", ""),
                                                              input_name=pr.get("input_name") or None)
                exact_landing = final == u
                pr.update({
                    "landing_status": status, "landing_method": "GET",
                    "landing_content_type": ctype, "landing_same_host": probe_same_host,
                    "landing_in_scope": probe_in_scope, "landing_html": probe_html,
                    "landing_robots_allowed": probe_robots,
                    "landing_ok": bool(isinstance(status, int) and 200 <= status < 300
                                       and probe_same_host and probe_in_scope and probe_html
                                       and probe_robots and (exact_landing or substituted)),
                })
                d["via_probe"] = pr["term"]
                if pr["landing_ok"] and substituted:
                    d["result_url_template"] = template
                    pr["result_url_template"] = template
                for artifact in d.get("terminal_artifacts") or []:
                    _record_artifact(artifact, source=u)
                if append_page:
                    pages.append(d)
                log(f"  [probe] {d['status']} {u[:100]}")
            except Exception as e:
                log(f"  ! probe landing {u}: {str(e)[:80]}")
        browser.close()
    out = {"site": site, "base_url": cfg.get("base_url"), "pages": pages, "probes": probes, "errors": errors,
           "blocks": blocks, "terminal_artifacts": terminal_artifacts,
           "robot_delay_s": max(delays_by_origin.values(), default=0.0),
           "robot_delays_by_origin": dict(delays_by_origin),
           "last_navigation_monotonic": last_navigation_at,
           "last_navigation_by_origin": dict(last_navigation_by_origin),
           "crawl_s": round(time.perf_counter() - t0, 1),
           "crawl_audit": request_audit.summary()}
    if budget_cut:
        out["truncated"] = "budget"
    return out
