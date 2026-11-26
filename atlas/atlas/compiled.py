"""HTTP replay: answer an exact repeat with one GET and an HTML parse, no browser.

Built OFFLINE from a task the browser path already answered and the verifier passed (task_index row). A row is
compiled only when all of these hold, else it stays on the browser path:
  * the script never types, fills, presses or submits (an action must really happen; a GET of the success page
    would fake it). Clicks and goto are fine: they only decide which URL the answer is on.
  * a plain GET of the verified final URL returns HTML whose text contains the verified answer;
  * the answer is the whole text of exactly one element, found again by a selector (nearest id ancestor, then
    tag+class steps) that yields exactly the verified answer on that HTML.
At replay: GET, same selector, then the same code checks as every reuse (answer on the page text, answer form).
Any miss returns None and the caller uses the browser. Every CANARY_EVERY-th replay also runs the browser and
compares; a mismatch disables the compiled row. The page text here is an innerText approximation (scripts, styles,
hidden elements dropped), so the canary is what keeps it honest.

ATLAS_HTTP_WIDE=1 (default off) adds two rules, each with the same replay checks and canary:
  * context: the answer is one exact piece of a short element's text. Stored: the element's selector and a regex of
    literal text on both sides (>= 12 chars, or the element's edge) around the answer's character shape; it must
    match exactly once across the selector's elements. When a task slot value is in that element, the context must
    include it, so the piece is keyed on the task, as the script was.
  * search: the script's only action is ONE typed query (plus Enter / a select), the query went out in a GET URL,
    and the run (rt.run_in_browser logs requests) sent no mutating request at all. Replay GETs that results URL,
    requires the final URL to be linked from it, then reads the
    final page. Real forms (2+ typed values, fill_form, checks, uploads, keys other than Enter, actions in loops),
    signed-in runs and action scripts without a request log stay on the browser. Scripts without actions are
    judged as before (clicks and goto only pick the URL); the request log is not applied to them.
"""
from __future__ import annotations

import ast
import inspect
import ipaddress
import json
import os
import re
import socket
import time
import urllib.parse
from html.parser import HTMLParser

import httpcore
import httpx

from .sites import registrable

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
SKIP = {"script", "style", "noscript", "template", "head", "svg", "iframe"}
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
BLOCK = {"p", "div", "li", "tr", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "header",
         "footer", "main", "nav", "ul", "ol", "table", "dd", "dt", "pre", "blockquote", "br", "figcaption"}
ACTION_CALLS = {"fill", "type", "press", "press_sequentially", "insert_text", "check", "uncheck", "set_checked",
                "select_option", "set_input_files", "fill_form", "search_form", "dispatch_event", "tap"}
CANARY_EVERY = 10
TYPE_CALLS = {"fill", "type", "press_sequentially", "insert_text", "search_form"}  # calls that send typed text
SEARCH_CALLS = TYPE_CALLS | {"press", "select_option"}  # the only actions a GET search may use
READ_METHODS = {"GET", "HEAD", "OPTIONS"}
CONTEXT_K = (12, 24, 48, 72)  # literal context tried on each side of the answer, shortest first
MAX_BYTES = 5 * 1024 * 1024
REDIRECTS = {301, 302, 303, 307, 308}
POLICY_VERSION = 2
COMMIT_WORDS = re.compile(r"(?i)(^|[^a-z])(buy|pay|checkout|purchase|order|delete|remove|send|submit|confirm|subscribe|register|sign[ -]?up|add[ -]?to[ -]?cart)([^a-z]|$)")


def WIDE_ON() -> bool:
    return os.environ.get("ATLAS_HTTP_WIDE", "0") == "1"  # off until the bench shows identical answers


class Node:
    __slots__ = ("tag", "attrs", "kids", "parent", "hidden")

    def __init__(self, tag, attrs, parent):
        self.tag, self.attrs, self.kids, self.parent = tag, attrs, [], parent
        style = (attrs.get("style") or "").replace(" ", "").lower()
        self.hidden = "hidden" in attrs or "display:none" in style

    @property
    def classes(self):
        return tuple(sorted((self.attrs.get("class") or "").split()))


class _Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#root", {}, None)
        self.cur = self.root

    def handle_starttag(self, tag, attrs):
        n = Node(tag, {k: (v or "") for k, v in attrs}, self.cur)
        self.cur.kids.append(n)
        if tag not in VOID:
            self.cur = n

    def handle_endtag(self, tag):
        c = self.cur
        while c is not self.root and c.tag != tag:
            c = c.parent
        if c is not self.root:
            self.cur = c.parent

    def handle_data(self, data):
        self.cur.kids.append(data)


def parse(html: str) -> Node:
    t = _Tree()
    t.feed(html)
    return t.root


def text_of(n, out=None) -> str:
    """innerText approximation: skip non-rendered and hidden subtrees, newline around block elements."""
    top = out is None
    out = [] if top else out
    if isinstance(n, str):
        out.append(n)
    elif n.tag not in SKIP and not n.hidden:
        if n.tag in BLOCK:
            out.append("\n")
        for k in n.kids:
            text_of(k, out)
        if n.tag in BLOCK:
            out.append("\n")
    return "".join(out) if top else ""


def norm(s: str) -> str:
    return " ".join((s or "").split())


def walk(n):
    if isinstance(n, Node):
        yield n
        for k in n.kids:
            yield from walk(k)


def page_text(root: Node) -> str:
    """Headings first, then main || body, 200,000 chars (PAGE_TEXT_GRADE_CAP): what the browser path grades on."""
    heads = [norm(text_of(n)) for n in walk(root) if n.tag in ("h1", "h2", "h3", "h4", "h5", "h6")]
    main = next((n for n in walk(root) if n.tag == "main"), None) or next((n for n in walk(root) if n.tag == "body"), root)
    body = "\n".join(norm(line) for line in text_of(main).split("\n") if line.strip())
    heads = "\n".join(h for h in heads[:400] if h)
    return ((heads + "\n" + body) if heads and body else (heads or body))[:200000]


def answer_around(full: str, ans, width: int = 3000) -> str:
    """The text around the answer's first occurrence in the whole body (same as rt.ANSWER_AROUND_JS)."""
    flat = " ".join(full.split())
    i = flat.casefold().find(" ".join(str(ans).split()).casefold())
    return "" if i < 0 else flat[max(0, i - width): i + len(str(ans)) + width]


def page_full(root: Node) -> str:
    """The whole main || body text (Atlas's own grounding on long pages; graders read page_text)."""
    main = next((n for n in walk(root) if n.tag == "main"), None) or next((n for n in walk(root) if n.tag == "body"), root)
    return "\n".join(norm(line) for line in text_of(main).split("\n") if line.strip())[:400000]


def selector_for(n: Node) -> dict:
    steps = []
    c = n
    while c.parent is not None and c.tag != "#root":
        if c.attrs.get("id") and c is not n:
            return {"id": c.attrs["id"], "steps": list(reversed(steps))}
        steps.append([c.tag, list(c.classes)])
        c = c.parent
    return {"id": None, "steps": list(reversed(steps))}


def select(root: Node, sel: dict) -> list[Node]:
    if sel.get("id"):
        start = [n for n in walk(root) if n.attrs.get("id") == sel["id"]]
    else:
        start = [root]
    cur = start
    for tag, classes in sel["steps"]:
        nxt = []
        for c in cur:
            nxt += [k for k in c.kids if isinstance(k, Node) and k.tag == tag and list(k.classes) == classes]
        cur = nxt
    return cur


def _call_name(f) -> str:
    return f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""


def _action_aliases(tree) -> dict[str, str]:
    """Simple static aliasing: f = page.fill / fill_form / helper, one pass is enough for generated scripts."""
    aliases = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
            name = _call_name(n.value.func if isinstance(n.value, ast.Call) else n.value)
            if name in ACTION_CALLS:
                aliases[n.targets[0].id] = name
    return aliases


def indirect_action_refusal(code: str) -> str | None:
    """None when actions are direct enough to classify; otherwise why compilation is unsafe."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return "unparseable script"
    aliases = _action_aliases(tree)
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        f = n.func
        name = _call_name(f)
        if isinstance(f, (ast.Subscript, ast.Call, ast.Lambda, ast.IfExp)):
            return "indirect/dynamic action call"
        if name in aliases or (isinstance(f, ast.Name) and f.id in aliases):
            return f"indirect action {aliases.get(name) or aliases.get(f.id)}"
    return None


def commit_click_refusal(code: str) -> str | None:
    """A click is navigation only when nothing about its target looks like a committing control."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return "unparseable script"
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and _call_name(n.func) == "click":
            text = " ".join(x.value for x in ast.walk(n) if isinstance(x, ast.Constant) and isinstance(x.value, str))
            if COMMIT_WORDS.search(text) or re.search(r"type\s*=\s*['\"]?submit|input[^\]]*submit", text, re.I):
                return "commit-like click target"
    return None


def is_action_script(code: str) -> bool:
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return True
    aliases = _action_aliases(tree)
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            f = n.func
            name = _call_name(f)
            if name in ACTION_CALLS or name in aliases or (isinstance(f, ast.Name) and f.id in aliases):
                return True
            if isinstance(f, ast.Attribute) and f.attr == "keyboard":
                return True
            if isinstance(f, (ast.Subscript, ast.Call, ast.Lambda, ast.IfExp)):
                return True
    return False


def search_refusal(code: str) -> str | None:
    """None if the script's only action is one typed query (Enter or a select may follow), else why not."""
    tree = ast.parse(code)
    for loop in (n for n in ast.walk(tree) if isinstance(n, (ast.For, ast.While, ast.comprehension))):
        if any(isinstance(c, ast.Call) and _call_name(c.func) in ACTION_CALLS for c in ast.walk(loop)):
            return "an action inside a loop"
    typed = 0
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        name = _call_name(n.func)
        if isinstance(n.func, ast.Attribute) and n.func.attr == "keyboard":
            return "raw keyboard call"
        if name in ACTION_CALLS and name not in SEARCH_CALLS:
            return f"action {name}"
        if name == "press":
            key = n.args[-1] if n.args else None
            if not (isinstance(key, ast.Constant) and key.value == "Enter"):
                return "a key press other than Enter"
        typed += name in TYPE_CALLS
    return None if typed == 1 else f"{typed} typed values (a search types exactly one)"


def _same_url(a: str, b: str) -> bool:
    def k(u):
        return urllib.parse.urldefrag(u)[0].rstrip("/")
    return k(a) == k(b)


def links_to(root: Node, base: str, target: str) -> bool:
    return any(_same_url(urllib.parse.urljoin(base, n.attrs["href"]), target)
               for n in walk(root) if n.tag == "a" and n.attrs.get("href"))


def write_refusal(requests, final_url: str) -> str | None:
    """Positive read-only evidence is required: ANY mutating method in the browser request log is a
    possible write, wherever it went and whether or not it carried a slot value."""
    for m, u, nav, *sent in requests or []:
        method = str(m).upper()
        if method not in READ_METHODS:
            return f"run sent a {method} request to {urllib.parse.urlsplit(u).netloc}"
    return None


def search_hop(code: str, requests, params: dict | None, final_url: str) -> tuple[str | None, str]:
    """(results URL, "ok") if the run was a read-only GET search with one typed query, else (None, why)."""
    why = search_refusal(code)
    if why:
        return None, f"script performs an action ({why})"
    if requests is None:
        return None, "script performs an action and the run has no request log"
    why = write_refusal(requests, final_url)
    if why:
        return None, why
    vals = [str(v).casefold() for v in (params or {}).values() if str(v).strip()]
    navs = [u for m, u, nav, *_ in requests if nav and not _same_url(u, final_url)]
    hits = [u for u in navs
            if any(v in urllib.parse.unquote_plus(urllib.parse.urlsplit(u).query).casefold() for v in vals)]
    if not hits:
        return None, "the query did not go out in a GET URL"
    return hits[-1], "ok"


def _host_ips(host: str):
    host = (host or "").strip("[]").split("%", 1)[0]
    try:
        return [ipaddress.ip_address(host)]
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return []
    out = []
    for info in infos:
        try:
            out.append(ipaddress.ip_address(info[4][0]))
        except ValueError:
            pass
    return out


def _private_ip(ip) -> bool:
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified


def _allowed_redirect_host(host: str, origin: str, allow_hosts) -> bool:
    host, origin = host.lower(), origin.lower()
    if registrable(host) == registrable(origin):
        return True
    allowed = {x.strip().lower() for x in os.environ.get("ATLAS_HTTP_ALLOW_HOSTS", "").split(",") if x.strip()}
    allowed |= {x.lower() for x in (allow_hosts or [])}
    return host in allowed or registrable(host) in allowed


def _validate_fetch_url(url: str, origin_host: str, allow_hosts=None):
    """Validate a fetch URL and return the resolved IP the connection must use.

    Resolution is mandatory even when private addresses are explicitly allowed: a host that cannot be
    resolved fails closed, and the returned address (not the host name) is what httpx connects to.
    """
    p = urllib.parse.urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise ValueError(f"unsafe URL scheme for HTTP replay: {p.scheme or 'none'}")
    try:
        p.port
    except ValueError as e:
        raise ValueError(f"unsafe URL port for HTTP replay: {e}") from e
    host = p.hostname.lower()
    ips = _host_ips(host)
    if not ips:
        raise ValueError(f"unverifiable address refused: {host}")
    if os.environ.get("ATLAS_ALLOW_PRIVATE") != "1" and any(_private_ip(ip) for ip in ips):
        raise ValueError(f"private or unverifiable address refused: {host}")
    if not _allowed_redirect_host(host, origin_host, allow_hosts):
        raise ValueError(f"cross-host redirect refused: {host}")
    return ips[0]


def _pin_key(host) -> str:
    """Canonical connection-pool host key, matching httpcore's ASCII/IDNA form."""
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    host = (host or "").strip("[]").split("%", 1)[0].rstrip(".").lower()
    try:
        return host.encode("idna").decode("ascii")
    except UnicodeError:
        return host


class _PinnedNetworkBackend:
    """httpcore network backend that connects only to addresses validated and pinned by fetch().

    The logical host remains visible to httpx/httpcore, so Host, TLS SNI, certificate verification and
    cookie scoping all use example.com rather than the pinned IP. Only the TCP peer address is substituted.
    """

    def __init__(self):
        self._pins = {}
        self._backend = httpcore.SyncBackend()

    def pin(self, host: str, ip) -> None:
        self._pins[_pin_key(host)] = str(ip)

    def connect_tcp(self, host: str, port: int, timeout=None, local_address=None, socket_options=None):
        key = _pin_key(host)
        ip = self._pins.get(key)
        if ip is None:
            raise httpcore.ConnectError(f"no validated pinned address for {key or host}")
        return self._backend.connect_tcp(ip, port, timeout=timeout, local_address=local_address,
                                         socket_options=socket_options)

    def connect_unix_socket(self, *args, **kwargs):
        return self._backend.connect_unix_socket(*args, **kwargs)

    def sleep(self, seconds):
        return self._backend.sleep(seconds)


class _PinnedHTTPTransport(httpx.HTTPTransport):
    """Direct HTTP transport using the pinned backend. Proxies are intentionally not used: a proxy, not
    this process, would choose the remote address, so connection pinning cannot be enforced through one."""

    def __init__(self, backend: _PinnedNetworkBackend):
        self._pool = httpcore.ConnectionPool(
            ssl_context=httpx.create_ssl_context(verify=True, trust_env=True),
            max_connections=10,
            max_keepalive_connections=0,
            keepalive_expiry=0,
            http1=True,
            http2=False,
            retries=0,
            network_backend=backend,
        )


_HTTPX_CLIENT = httpx.Client


def _clear_cookies(client) -> None:
    cookies = getattr(client, "cookies", None)
    clear = getattr(cookies, "clear", None)
    if callable(clear):
        clear()


def _client_kwargs_for(fn, kwargs: dict) -> dict:
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return kwargs
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params):
        return kwargs
    names = {p.name for p in params}
    return {k: v for k, v in kwargs.items() if k in names}


def fetch(url: str, timeout: float = 15.0, allow_hosts=None) -> tuple[str, str, int]:
    """GET with manual redirect validation and transport-layer connection pinning: http(s) only, same
    registrable host unless explicitly allowed, no private/loopback/link-local/reserved addresses (unless
    ATLAS_ALLOW_PRIVATE=1), DNS resolution mandatory, the validated IP used for the connection, max 5 hops
    and 5 MB. URLs stay logical (never IP-rewritten); cookies are dropped on every cross-host redirect hop."""
    origin = urllib.parse.urlsplit(url).hostname or ""
    current, hops = url, 0
    backend = _PinnedNetworkBackend()
    headers = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9", "Connection": "close"}
    client_kwargs = {"follow_redirects": False, "timeout": timeout, "headers": headers,
                     "transport": _PinnedHTTPTransport(backend)}
    with httpx.Client(**_client_kwargs_for(httpx.Client, client_kwargs)) as client:
        previous_host = None
        while True:
            ip = _validate_fetch_url(current, origin, allow_hosts)
            host = (urllib.parse.urlsplit(current).hostname or "").lower()
            backend.pin(host, ip)
            if previous_host is not None and host != previous_host:
                _clear_cookies(client)
            previous_host = host
            with client.stream("GET", current) as r:
                if r.status_code in REDIRECTS and r.headers.get("location"):
                    if hops >= 5:
                        raise ValueError("too many redirects")
                    # Join against the logical URL, so a relative redirect keeps its logical host.
                    current = urllib.parse.urljoin(current, r.headers["location"])
                    hops += 1
                    continue
                chunks, total = [], 0
                for chunk in r.iter_bytes(65536):
                    total += len(chunk)
                    if total > MAX_BYTES:
                        raise ValueError("response too large")
                    chunks.append(chunk)
                raw = b"".join(chunks)
                ctype = r.headers.get("content-type", "")
                text = raw.decode(r.encoding or "utf-8", errors="replace") if "html" in ctype else ""
                return text, current, r.status_code

def _shape(ans: str) -> str:
    """Regex of the answer's character runs: digits, letters, single spaces; other characters literally."""
    out = []
    for m in re.finditer(r"\d+|[^\W\d_]+|\s+|.", ans):
        t = m.group(0)
        out.append(r"\d+" if t.isdigit() else r"[^\W\d_]+" if t.isalpha() else " " if t.isspace() else re.escape(t))
    return "".join(out)


def extract(root: Node, entry: dict) -> tuple[str | None, int]:
    """(answer, hits): the whole text of the one selected element, or the one match of the context regex."""
    got = select(root, entry["selector"])
    if not entry.get("context"):
        return (norm(text_of(got[0])) if len(got) == 1 else None), len(got)
    rx = re.compile(entry["context"])
    hits = [m.group(1) for g in got for m in rx.finditer(norm(text_of(g)))]
    return (hits[0] if len(hits) == 1 else None), len(hits)


def context_rule(root: Node, want: str, params: dict | None) -> tuple[dict, str] | None:
    """(selector, regex) for the smallest element holding the answer once, with the shortest literal context that
    picks it out alone across all elements the selector matches; None if there is none."""
    vals = [norm(str(v)) for v in (params or {}).values() if norm(str(v))]
    cands = []
    for n in walk(root):
        if n.tag in SKIP or n.tag == "#root":
            continue
        t = norm(text_of(n))
        if t.count(want) == 1 and len(t) <= 2000:
            cands.append((len(t), n, t))
    cands.sort(key=lambda x: x[0])
    for _, n, t in cands[:40]:
        i = t.index(want)
        j = i + len(want)
        sel = selector_for(n)
        if not any(g is n for g in select(root, sel)):
            continue
        need = [v for v in vals if v in t[:i] + "\0" + t[j:]]  # slot values next to the answer must be in context
        for k in CONTEXT_K:
            left, right = t[max(0, i - k):i], t[j:j + k]
            if need and not all(v in left or v in right for v in need):
                continue
            if len(re.findall(r"\w", left + right)) < 3:  # the answer's shape alone must never pick the piece
                continue
            rx = (("^" if i <= k else "") + re.escape(left) + "(" + _shape(want) + ")" + re.escape(right)
                  + ("$" if j + k >= len(t) else ""))
            if extract(root, {"selector": sel, "context": rx}) == (want, 1):
                return sel, rx
    return None


def build(code: str, final_url: str, answer: str, requests=None, params: dict | None = None,
          wide: bool | None = None, authenticated: bool = False) -> tuple[dict | None, str]:
    """Compile one verified run. Returns (entry, reason). requests = the run's [method, url, main-frame nav] log;
    wide=None reads ATLAS_HTTP_WIDE."""
    wide = WIDE_ON() if wide is None else wide
    hops = []
    if authenticated or os.environ.get("ATLAS_STORAGE_STATE"):
        return None, "signed-in run"
    why = commit_click_refusal(code) or indirect_action_refusal(code)
    if why:
        return None, f"write-action safety: {why}"
    if requests is not None:
        why = write_refusal(requests, final_url)
        if why:
            return None, why
    if is_action_script(code):
        if not wide:
            return None, "script performs an action (fill/press/submit)"
        hop, why = search_hop(code, requests, params, final_url)
        if not hop:
            return None, why
        try:
            html, url, status = fetch(hop)
        except Exception as e:  # noqa: BLE001
            return None, f"search fetch failed: {type(e).__name__}"
        if status != 200 or not html or not links_to(parse(html), url, final_url):
            return None, f"GET search results ({status}) do not link the final page"
        hops = [hop]
    if not norm(answer):
        return None, "empty answer"
    try:
        html, url, status = fetch(final_url)
    except Exception as e:  # noqa: BLE001
        return None, f"fetch failed: {type(e).__name__}"
    if status != 200 or not html:
        return None, f"GET returned {status} / not HTML"
    root = parse(html)
    want = norm(answer)
    if want.casefold() not in page_text(root).casefold():
        return None, "answer not in the GET page text (needs JS or the browser)"
    base = {"url": final_url, "final_url": url, "answer": answer, "policy_version": POLICY_VERSION,
            **({"hops": hops} if hops else {})}
    hits = [n for n in walk(root) if n.tag not in SKIP and norm(text_of(n)) == want]
    for n in sorted(hits, key=lambda n: -len(list(walk(n)))):  # outermost element with exactly this text
        sel = selector_for(n)
        got = select(root, sel)
        if len(got) == 1 and norm(text_of(got[0])) == want:
            return {**base, "selector": sel}, "ok"
    cx = context_rule(root, want, params) if wide else None
    if cx:
        return {**base, "selector": cx[0], "context": cx[1]}, "ok"
    return None, "no element whose whole text is the answer, with a unique selector"


def replay(entry: dict) -> dict:
    """Same result shape as a browser run (answer, final_url, final_text, error, run_s)."""
    t0 = time.perf_counter()
    if entry.get("policy_version") != POLICY_VERSION:
        return {"answer": None, "error": "stale compile policy", "run_s": 0.0}
    if (entry.get("context") or entry.get("hops")) and not WIDE_ON():
        return {"answer": None, "error": "compiled by a wide rule while ATLAS_HTTP_WIDE=0", "run_s": 0.0}
    try:
        for hop in entry.get("hops") or []:  # the search results must still link the final page
            html, url, status = fetch(hop)
            if status != 200:
                return {"answer": None, "error": f"search hop returned HTTP {status}",
                        "run_s": round(time.perf_counter() - t0, 3)}
            if not html or not links_to(parse(html), url, entry["url"]):
                return {"answer": None, "error": f"search hop no longer links the final page (status {status})",
                        "run_s": round(time.perf_counter() - t0, 3)}
        html, url, status = fetch(entry["url"])
        if status != 200:
            return {"answer": None, "error": f"final page returned HTTP {status}",
                    "run_s": round(time.perf_counter() - t0, 3)}
    except Exception as e:  # noqa: BLE001
        return {"answer": None, "error": f"fetch: {type(e).__name__}", "run_s": round(time.perf_counter() - t0, 3)}
    root = parse(html) if html else None
    ans, hits = extract(root, entry) if root else (None, 0)
    title = next((norm(text_of(n)) for n in walk(root) if n.tag == "title"), "") if root else ""
    text = page_text(root) if root else ""
    around = answer_around(page_full(root), ans) if root and ans and len(text) >= 200000 else ""
    return {"answer": ans, "final_url": url, "final_text": text, "final_title": title,
            **({"full_text": around} if around else {}),
            "error": None if ans else f"selector matched {hits} {'pieces' if entry.get('context') else 'elements'} "
                                      f"(status {status})",
            "run_s": round(time.perf_counter() - t0, 3), "http": True}

def same_answer(a, b) -> bool:
    return norm(str(a or "")).casefold() == norm(str(b or "")).casefold()


def dumps(entry: dict) -> str:
    return json.dumps(entry, ensure_ascii=False)
