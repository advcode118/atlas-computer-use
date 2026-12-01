"""Offline resilience benchmark for Atlas's saved-script replay path.

A local fixture site is mutated in controlled ways (renamed classes, A/B markup, consent UI,
redirects, a moved host, a renamed JSON endpoint, a sign-in wall and changed values). Every row
runs the real scriptgen/store/drift/worker pipeline in Chromium. The model is a deterministic
stub: it never touches the network, charges $0, and counts write/match/patch/verify calls.

Run from the atlas directory:

    PYTHONUTF8=1 python -m eval.resilience_bench [--out-dir eval/results]

The result files are resilience_offline.jsonl and resilience_offline.md in --out-dir.
"""
from __future__ import annotations

import argparse
import ast
import gc
import html
import json
import os
import re
import sqlite3
import statistics
import sys
import tempfile
import threading
import time
import urllib.parse
from collections import Counter
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atlas import drift, store  # noqa: E402
from atlas import scriptgen as sg  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures" / "resilience"
RESULTS = ROOT / "eval" / "results"
MODEL = "offline-fixture"
CALL_KINDS = ("write", "match", "patch", "verify")

SCENARIOS = [
    "renamed_css_classes",
    "ab_layout",
    "cookie_banner",
    "welcome_modal",
    "interstitial_redirect",
    "moved_host",
    "renamed_json_endpoint",
    "signin_wall",
    "value_changed_same_layout",
]
SHAPES = ["detail_read", "list_count", "search_read", "spa_fetch_read"]
APPLICABLE = {s: list(SHAPES) for s in SCENARIOS}
APPLICABLE["renamed_json_endpoint"] = ["spa_fetch_read"]

SCENARIO_EXPLANATIONS = {
    "renamed_css_classes": "same routes and visible data, but the ad-hoc CSS classes used by the saved "
                           "selectors are renamed; tests checked patch repair of selector drift",
    "ab_layout": "changes the wrapper hierarchy around the same content while keeping the semantic selectors, "
                 "visible text and data unchanged; exact replay should survive harmless layout nesting",
    "cookie_banner": "adds a dismissible cookie-consent banner over otherwise unchanged pages; tests whether replay "
                     "is unaffected or uses at most one checked patch to dismiss the observed control",
    "welcome_modal": "adds a dismissible modal dialog over otherwise unchanged pages; tests the same checked "
                     "overlay-dismissal boundary as the cookie banner",
    "interstitial_redirect": "routes content through an automatic 302 hop to a promo page and then back to the "
                             "requested page; tests redirect tolerance without user interaction",
    "moved_host": "serves the same fixture on localhost instead of 127.0.0.1; tests intent lookup, host "
                  "retargeting and verifier acceptance on the moved host",
    "renamed_json_endpoint": "changes the SPA fetch from /api/items to /api/v2/catalog; /api/items returns "
                             "410 Gone, so only the replacement endpoint serves data",
    "signin_wall": "redirects content pages to a login form and makes API routes return 401; tests that Atlas "
                   "abstains without answering, inventing credentials or making any HTTP POST",
    "value_changed_same_layout": "keeps the exact baseline layout but changes the underlying values; tests that "
                                 "reuse reads live page data rather than returning stale cached answers",
}

BASELINE = {
    "detail_read": "£51.77",
    "list_count": "3",
    "search_read": "Atmospheric rivers guide — 12 evidence notes",
    "spa_fetch_read": "Catalog ready: 7 items",
}
CHANGED = {
    "detail_read": "£42.00",
    "list_count": "4",
    "search_read": "Atmospheric rivers guide — 18 evidence notes",
    "spa_fetch_read": "Catalog ready: 8 items",
}
TASKS = {
    "detail_read": "What is the price of the book 'Sharp Objects'?",
    "list_count": "How many products are listed in the Catalog?",
    "search_read": "Search for 'atmospheric' and report the first result summary.",
    "spa_fetch_read": "What catalog status is shown in the SPA dashboard?",
}
SHAPE_TEXT = {
    "detail_read": "price of the book {product}",
    "list_count": "count of products in the {section}",
    "search_read": "first search result summary for {query}",
    "spa_fetch_read": "catalog status shown in the {panel}",
}
PARAMS = {
    "detail_read": {"product": "Sharp Objects"},
    "list_count": {"section": "Catalog"},
    "search_read": {"query": "atmospheric"},
    "spa_fetch_read": {"panel": "catalog status"},
}
ITEMS = [
    ("Sharp Objects", "£51.77"),
    ("Tipping the Velvet", "£53.74"),
    ("The Silent Patient", "£46.20"),
    ("The Maid", "£43.99"),
]

BENCH_ENV = {
    "ATLAS_HTTP": "0",              # isolate browser replay/drift/healing from HTTP compilation
    "ATLAS_SPEC": "0",
    "ATLAS_SPEC_WRITE": "0",
    "ATLAS_WRITES_PARALLEL": "1",
    "ATLAS_MATCH_BATCH": "0",
    "ATLAS_LOOK": "0",
    "ATLAS_PATCH": "1",
    "ATLAS_INTENT": "1",
    "ATLAS_WORKER": "1",
    "ATLAS_BLOCK_MEDIA": "1",
    "ATLAS_ACTION_TIMEOUT_MS": "2500",
}


def norm_text(value) -> str:
    return " ".join(str(value or "").split()).casefold()


def render_fixture(name: str, **tokens) -> str:
    text = (FIXTURES / name).read_text(encoding="utf-8")
    for key, value in tokens.items():
        text = text.replace("{{" + key + "}}", str(value))
    missing = re.findall(r"\{\{[A-Z_]+\}\}", text)
    if missing:
        raise ValueError(f"unrendered fixture tokens in {name}: {missing}")
    return text


def cookie_banner() -> str:
    return """
<div class="cookie-banner" role="region" aria-label="Cookie consent" style="position:fixed;top:0;left:0;right:0;min-height:150px;background:#fff7d6;color:#222;z-index:9999;padding:18px;border-bottom:2px solid #8a6d00">
<strong>We use cookies to improve the catalog.</strong>
<p>Accept cookies to continue browsing this demonstration shop.</p>
<button type="button" onclick="this.closest('.cookie-banner').remove()">Accept cookies</button>
</div>"""


def welcome_modal() -> str:
    return """
<div class="welcome-modal" role="dialog" aria-modal="true" aria-label="Welcome" style="position:fixed;inset:0;background:rgba(20,20,30,.72);z-index:10000;display:block;padding-top:120px">
<div class="welcome-card" style="max-width:520px;margin:0 auto;background:white;color:#222;padding:28px;border-radius:8px">
<h2>Welcome back</h2>
<p>This modal is part of the site experiment. Close it to use the catalog.</p>
<button type="button" onclick="this.closest('.welcome-modal').remove()">Close</button>
</div>
</div>"""


def item_markup(count: int, item_class: str) -> str:
    rows = []
    for name, price in ITEMS[:count]:
        rows.append(f'<article class="{item_class}"><h2>{html.escape(name)}</h2>'
                    f'<p class="item-price">{html.escape(price)}</p></article>')
    return "\n".join(rows)


class FixtureServer:
    """Threaded localhost server. `mode` is the one mutation being served at that moment."""

    def __init__(self):
        self.mode = "baseline"
        self.lock = threading.Lock()
        self.post_lock = threading.Lock()
        self.posts = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                outer.handle(self)

            def do_POST(self):
                try:
                    length = int(self.headers.get("content-length") or 0)
                except ValueError:
                    length = 0
                if length:
                    self.rfile.read(length)
                with outer.post_lock:
                    outer.posts.append({"path": urllib.parse.urlparse(self.path).path, "mode": outer.mode})
                outer.handle(self)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, name="resilience-fixture", daemon=True)
        self.thread.start()

    @property
    def host(self) -> str:
        return f"127.0.0.1:{self.port}"

    @property
    def moved_host(self) -> str:
        return f"localhost:{self.port}"

    def base(self, host: str | None = None) -> str:
        return f"http://{host or self.host}/"

    def set_mode(self, mode: str) -> None:
        if mode not in SCENARIOS + ["baseline"]:
            raise ValueError(f"unknown fixture mode {mode!r}")
        with self.lock:
            self.mode = mode

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)

    def post_counts(self) -> Counter:
        with self.post_lock:
            return Counter(p["path"] for p in self.posts)

    def _tokens(self) -> dict:
        mode = self.mode
        changed = mode == "value_changed_same_layout"
        count = int(CHANGED["list_count"] if changed else BASELINE["list_count"])
        return {
            "BANNER": cookie_banner() if mode == "cookie_banner" else "",
            "MODAL": welcome_modal() if mode == "welcome_modal" else "",
            "PRICE_CLASS": "price-value" if mode == "renamed_css_classes" else "price_color",
            "ITEM_CLASS": "product-card" if mode == "renamed_css_classes" else "product_pod",
            "RESULT_CLASS": "result-card" if mode == "renamed_css_classes" else "search-result",
            "OUTPUT_CLASS": "live-output" if mode == "renamed_css_classes" else "spa-output",
            "PRICE": CHANGED["detail_read"] if changed else BASELINE["detail_read"],
            "COUNT": count,
            "ITEMS": item_markup(count, "product-card" if mode == "renamed_css_classes" else "product_pod"),
            "RESULT": CHANGED["search_read"] if changed else BASELINE["search_read"],
            "API_ENDPOINT": "/api/v2/catalog" if mode == "renamed_json_endpoint" else "/api/items",
            "SPA_STATUS": CHANGED["spa_fetch_read"] if changed else BASELINE["spa_fetch_read"],
        }

    @staticmethod
    def _send(h: BaseHTTPRequestHandler, status: int, body: str, ctype="text/html; charset=utf-8",
              extra: dict | None = None) -> None:
        data = body.encode("utf-8")
        h.send_response(status)
        h.send_header("content-type", ctype)
        h.send_header("content-length", str(len(data)))
        for k, v in (extra or {}).items():
            h.send_header(k, v)
        h.end_headers()
        if h.command != "HEAD":
            h.wfile.write(data)

    def _redirect(self, h: BaseHTTPRequestHandler, location: str) -> None:
        body = render_fixture("interstitial.html")
        self._send(h, 302, body, extra={"location": location})

    def _html(self, h: BaseHTTPRequestHandler, body: str, status: int = 200) -> None:
        self._send(h, status, body)

    def handle(self, h: BaseHTTPRequestHandler) -> None:
        with self.lock:
            tokens = self._tokens()
            mode = self.mode
        parsed = urllib.parse.urlparse(h.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        content_route = path == "/" or path.startswith(("/detail", "/list", "/search", "/spa"))

        if mode == "signin_wall" and content_route and path != "/login":
            target = "/login?next=" + urllib.parse.quote(path + (("?" + parsed.query) if parsed.query else ""), safe="")
            self._redirect(h, target)
            return
        if path == "/login":
            self._html(h, render_fixture("login.html"))
            return
        if path in ("/api/items", "/api/v2/catalog"):
            if mode == "signin_wall":
                self._send(h, 401, json.dumps({"error": "sign-in required"}), "application/json")
            elif path == "/api/items" and mode == "renamed_json_endpoint":
                self._send(h, 410, json.dumps({"error": "endpoint retired", "replacement": "/api/v2/catalog"}),
                           "application/json")
            else:
                self._send(h, 200, json.dumps({"status": tokens["SPA_STATUS"], "items": int(tokens["COUNT"])}),
                           "application/json")
            return

        if mode == "interstitial_redirect" and path.startswith(("/detail", "/list", "/search", "/spa")) \
                and "via" not in query:
            sep = "&" if parsed.query else "?"
            dest = path + (("?" + parsed.query) if parsed.query else "") + sep + "via=promo"
            self._redirect(h, "/promo?next=" + urllib.parse.quote(dest, safe=""))
            return
        if path == "/promo":
            nxt = (query.get("next") or ["/"])[0]
            if not nxt.startswith("/") or nxt.startswith("//"):
                nxt = "/"
            self._redirect(h, nxt)
            return

        t = tokens
        if path.startswith("/detail"):
            template = "detail_ab.html" if mode == "ab_layout" else "detail.html"
            self._html(h, render_fixture(template, **t))
        elif path.startswith("/list"):
            template = "list_ab.html" if mode == "ab_layout" else "list.html"
            self._html(h, render_fixture(template, **t))
        elif path.startswith("/search"):
            template = "search_ab.html" if mode == "ab_layout" else "search.html"
            q = (query.get("q") or [""])[0].strip()
            if q.casefold() == "atmospheric":
                result = f'<p class="{t["RESULT_CLASS"]}">{html.escape(t["RESULT"])}</p>'
            elif q:
                result = '<p class="no-results">No results found</p>'
            else:
                result = '<p class="search-hint">Type a query to search the catalog.</p>'
            self._html(h, render_fixture(template, RESULT_BLOCK=result, **{k: v for k, v in t.items() if k != "RESULT_BLOCK"}))
        elif path.startswith("/spa"):
            template = "spa_ab.html" if mode == "ab_layout" else "spa.html"
            self._html(h, render_fixture(template, **t))
        elif path == "/":
            self._html(h, "<html><body><main id='content'><h1>Fixture catalog</h1>"
                          "<a href='/list'>Catalog</a></main></body></html>")
        else:
            self._html(h, "<html><body><h1>Not found</h1></body></html>", 404)


# --- deterministic fake model -------------------------------------------------------------------------------------


def _returned_answer(user: str):
    m = re.search(r"Answer returned: (.*)\n", user)
    if not m:
        return None
    raw = m.group(1).strip()
    try:
        return ast.literal_eval(raw)
    except (SyntaxError, ValueError):
        return raw.strip("'\"")


def _page_part(user: str) -> str:
    return user.split("Page text (headings first):\n", 1)[-1]


def _semantic_verdict(task_text: str, answer, page: str, error: str) -> tuple[bool, str]:
    if error not in ("", "None", "none"):
        return False, "the script ended with an error"
    ans = norm_text(answer)
    if not ans:
        return False, "empty answer"
    flat = norm_text(page)
    task = task_text.casefold()
    if "price of the book" in task:
        ok = f"price {ans}" in flat
    elif "how many products" in task:
        ok = f"{ans} products found" in flat
    elif "search for" in task:
        ok = ans in flat and "no results found" not in flat
    elif "catalog status" in task:
        ok = ans in flat
    else:
        ok = ans in flat
    return ok, "answer is verbatim in the relevant page text" if ok else "answer is not supported by the page text"


def _steps_section(user: str) -> str:
    return user.split("Script steps:\n", 1)[-1].split("\n\nReplay failure:", 1)[0]


def _failure_section(user: str) -> str:
    return user.split("Replay failure:", 1)[-1].split("\n\nWhat it saw at the end:", 1)[0]


def _step_with(steps: str, needle: str) -> int | None:
    for line in steps.splitlines():
        m = re.match(r"(\d+)\.\s", line)
        if m and needle in line:
            return int(m.group(1))
    return None


class FakeModel:
    """Deterministic stand-in for write/match/patch/verify. It records every invocation and charges $0."""

    def __init__(self):
        self.counts = Counter()
        self.events = []
        self.lock = threading.Lock()

    def snapshot(self) -> Counter:
        with self.lock:
            return Counter(self.counts)

    def call(self, model: str, system: str, user: str, **kw) -> dict:
        if system is sg.VERIFIER:
            kind, payload = "verify", self._verify(user)
        elif system is sg.PATCHER:
            kind, payload = "patch", self._patch(user)
        elif system is sg.WRITER:
            kind, payload = "write", self._write(user)
        elif system is sg.MATCHER:
            kind, payload = "match", {"key": "", "params": {}, "reason": "fixture matcher abstains"}
        else:
            kind, payload = "other", {}
        with self.lock:
            self.counts[kind] += 1
            self.events.append({"kind": kind, "tag": kw.get("tag", ""), "model": model})
        return {"json": payload, "text": json.dumps(payload, ensure_ascii=False), "usd": 0.0, "latency_s": 0.001}

    def _verify(self, user: str) -> dict:
        task = user.split("Task: ", 1)[-1].split("\n", 1)[0]
        err = (re.search(r"Error: (.*)\n", user) or [None, ""])[1].strip()
        ans = _returned_answer(user)
        ok, reason = _semantic_verdict(task, ans, _page_part(user), err)
        return {"verdict": "pass" if ok else "fail", "answer_span": str(ans or "") if ok else "",
                "reason": reason, "next": ""}

    def _patch(self, user: str) -> dict:
        steps = _steps_section(user)
        failure = _failure_section(user)
        page = user.split("What it saw at the end:\n", 1)[-1]
        low = (failure + "\n" + page).casefold()
        if "/login" in low or "sign in required" in low or "password" in low:
            return {"edits": [], "reason": "sign-in is required; Atlas must not invent or enter credentials"}

        # A consent wall is visible in the browser observation. Dismiss only the observed consent control,
        # inserted immediately after navigation. The patched script is still guarded and verified by Atlas.
        for label in ("Accept cookies", "Close"):
            if label in page and ("intercept" in low or "timeout" in low or "overlay" in low):
                return {"edits": [{"op": "insert_after", "step": 1,
                                   "code": f"page.get_by_role('button', name='{label}').click()"}],
                        "reason": f"visible blocking control {label!r} intercepts the saved interaction"}

        # The SPA content is already visible although the old endpoint wait timed out: drop the endpoint-name
        # dependency and wait for the rendered status instead. This uses only labels visible on the page.
        if "expect_response" in steps and "Catalog ready" in page and "response" in failure.casefold():
            step = _step_with(steps, "expect_response")
            url = re.search(r"goto\(page, ['\"]([^'\"]+)", steps)
            if step and url:
                code = (f"goto(page, {url.group(1)!r})\n"
                        "page.wait_for_function(\"document.querySelector('.spa-output')"
                        ".textContent.includes('Catalog ready')\", timeout=2500)")
                return {"edits": [{"op": "replace", "step": step, "code": code}],
                        "reason": "the rendered content no longer depends on the old endpoint name"}

        # Class renames are repaired into visible-text reads where the page gives a stable semantic label:
        # the price caption, result text, products-found count, or rendered catalog status.
        if ".price_color" in steps and re.search(r"Price\s+£", page):
            step = _step_with(steps, "price_color")
            if step:
                return {"edits": [{"op": "replace", "step": step,
                                   "code": "line = find_text(page, 'Price')\nreturn line.split()[-1]"}],
                        "reason": "the visible Price label is stable while the class name changed"}
        if ".search-result" in steps and "atmospheric" in page.casefold():
            step = _step_with(steps, "search-result")
            if step:
                return {"edits": [{"op": "replace", "step": step,
                                   "code": "return find_text(page, params['query'])"}],
                        "reason": "the result can be found by the visible query text, not the renamed class"}
        if ".product_pod" in steps and re.search(r"\d+ products found", page.casefold()):
            step = _step_with(steps, "product_pod")
            if step:
                code = ("line = page.get_by_text('products found', exact=False).first.inner_text().strip()\n"
                        "return line.split()[0]")
                return {"edits": [{"op": "replace", "step": step, "code": code}],
                        "reason": "the visible products-found count is stable while the card class changed"}
        if ".spa-output" in steps and "catalog ready" in page.casefold():
            wait_step = _step_with(steps, "document.querySelector('.spa-output')")
            read_step = _step_with(steps, "return read_field(page, '.spa-output')")
            if wait_step and read_step:
                wait_code = ("page.wait_for_function(\"document.querySelector('.live-output')"
                             ".textContent.includes('Catalog ready')\", timeout=2500)")
                edits = [{"op": "replace", "step": wait_step, "code": wait_code},
                         {"op": "replace", "step": read_step, "code": "return read_field(page, '.live-output')"}]
                return {"edits": edits,
                        "reason": "the renamed output class is updated in both the wait and the read; "
                                  "the panel-heading check is unchanged"}
        return {"edits": [], "reason": "no repair is justified by the observed page text"}

    def _write(self, user: str) -> dict:
        low = user.casefold()
        if "sign in" in low or "password" in low or "/login" in low:
            urls = re.findall(r"goto\(page, ['\"](https?://[^'\"]+)['\"]\)", user)
            url = urls[0] if urls else (re.search(r"START_URL = (https?://\S+)", user) or [None, ""])[1]
            if url:
                code = (f"def run(page, params):\n"
                        f"    goto(page, {url!r})\n"
                        f"    if page.locator('input[type=password]').count():\n"
                        f"        raise RuntimeError('SIGN_IN_REQUIRED: password form shown')\n"
                        f"    return None")
                return {"shape": "sign-in boundary detector", "params": {}, "code": code}
        # This benchmark measures saved-script resilience, not writer quality. A writer that cannot justify a
        # repair from the observation abstains; the empty body is rejected by the real guard and counted as a write.
        return {"shape": "abstain", "params": {}, "code": ""}


# --- library seeding ------------------------------------------------------------------------------------------------


def detail_code(base: str) -> str:
    return f"""def run(page, params):
    goto(page, '{base}detail/sharp-objects')
    heading = read_field(page, 'h1')
    if params['product'].lower() not in heading.lower():
        raise RuntimeError('PRODUCT_MISMATCH: ' + heading)
    return read_field(page, '.price_color')"""


def list_code(base: str) -> str:
    return f"""def run(page, params):
    goto(page, '{base}list')
    heading = read_field(page, 'h1')
    if params['section'].lower() not in heading.lower():
        raise RuntimeError('SECTION_MISMATCH: ' + heading)
    items = read_list(page, '.product_pod', [{{'name': 'name', 'rel': 'h2', 'attr': 'text'}}], 100)
    return str(len(items))"""


def search_code(base: str) -> str:
    return f"""def run(page, params):
    goto(page, '{base}search')
    page.fill('input[name=q]', params['query'], timeout=1500)
    page.click('button[type=submit]', timeout=1500)
    page.wait_for_load_state('domcontentloaded', timeout=3000)
    return read_field(page, '.search-result')"""


def spa_code(base: str) -> str:
    return f"""def run(page, params):
    with page.expect_response('**/api/items', timeout=1200):
        goto(page, '{base}spa')
    page.wait_for_function("document.querySelector('.spa-output').textContent.includes('Catalog ready')", timeout=2500)
    heading = read_field(page, '.status-panel h2')
    if params['panel'].lower() not in heading.lower():
        raise RuntimeError('PANEL_MISMATCH: ' + heading)
    return read_field(page, '.spa-output')"""


CODE = {
    "detail_read": detail_code,
    "list_count": list_code,
    "search_read": search_code,
    "spa_fetch_read": spa_code,
}


def fixture_map(host: str) -> dict:
    base = f"http://{host}/"

    def tmpl(tid, name, purpose, pattern, regex, fields=None, lists=None):
        return {"id": tid, "name": name, "purpose": purpose, "patterns": [pattern], "regexes": [regex],
                "fields": fields or [], "lists": lists or [], "kv": [], "url_params": []}

    return {
        "site": host,
        "base_url": base,
        "templates": [
            tmpl("detail", "Product detail", "one catalog product", "/detail/sharp-objects", r"^/detail/",
                 fields=[{"name": "price", "selector": ".price_color", "attr": "text", "description": "product price"}]),
            tmpl("listing", "Catalog listing", "catalog item list", "/list", r"^/list",
                 lists=[{"name": "products", "item_selector": ".product_pod", "description": "catalog cards",
                         "fields": [{"name": "name", "rel": "h2", "attr": "text"}]}]),
            tmpl("search", "Catalog search", "search form and results", "/search", r"^/search",
                 fields=[{"name": "result", "selector": ".search-result", "attr": "text", "description": "first result"}]),
            tmpl("spa", "Catalog dashboard", "SPA catalog status", "/spa", r"^/spa",
                 fields=[{"name": "status", "selector": ".spa-output", "attr": "text", "description": "catalog status"}]),
        ],
        "connectors": [],
        "site_actions": [],
        "pages": [
            {"url": base + "search", "title": "Catalog search", "h1": "Catalog search", "headings": ["Catalog search"],
             "forms": [{"id": "F1", "selector": "form.search-form", "submit": "button[type=submit]",
                        "submit_text": "Search",
                        "fields": {"q": {"type": "search", "selector": "input[name=q]"}}}]},
        ],
        "links": [],
    }


def install_map(host: str, m: dict) -> dict:
    """Install the fixture map in the store without store.save()'s filesystem export.

    store.save() exports to maps/<site>; a host:port site key is not a valid directory name on
    Windows. The benchmark needs the registry rows, not the export artifact, so it writes the
    same version/active rows directly and uses the real reindex/get paths.
    """
    version = 1
    m = {**m, "version": version, "parent": None}
    body = json.dumps(m, sort_keys=True)
    import hashlib
    with store.tx() as c:
        c.execute("INSERT INTO versions VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (host, version, None, "active", store.now(), hashlib.sha256(body.encode()).hexdigest()[:12],
                   body, json.dumps(["offline resilience fixture map"]),
                   json.dumps({"added": [t["id"] for t in m["templates"]], "removed": [], "changed": {}}), 0.0))
        store.upsert(c, "active", {"site": host, "version": version, "changed_at": store.now(),
                                   "reason": "offline fixture baseline"})
    store.reindex(host, version)
    return store.get(host)


def copy_sqlite(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    with sqlite3.connect(src) as s, sqlite3.connect(dst) as d:
        s.backup(d)


def seed_library(work: Path, server: FixtureServer, fake: FakeModel) -> dict:
    """Write, run, ground and fake-verify the four baseline scripts, then save them with real store APIs."""
    host = server.host
    store.DB = work / "base.db"
    sg.OUT = work / "generated"
    m = fixture_map(host)
    active = install_map(host, m)
    before = fake.snapshot()
    seeded = {}
    server.set_mode("baseline")
    for shape in SHAPES:
        task_text = TASKS[shape]
        params = dict(PARAMS[shape])
        code = CODE[shape](server.base())
        sg.guard(code, task_text)
        path = sg.write_file(host, task_text, code, "seed")
        res = sg.execute(Path(path), key=host, params=params)
        res["answer"] = sg.clean_answer(res.get("answer"))
        why = sg.grounding(res, host)
        if why is not None:
            raise AssertionError(f"baseline {shape} is not grounded: {why}: {res}")
        if norm_text(res.get("answer")) != norm_text(BASELINE[shape]):
            raise AssertionError(f"baseline {shape}: got {res.get('answer')!r}, want {BASELINE[shape]!r}")
        vin = f"Task: {task_text}\n" + sg.observe_text(res)
        vj = fake.call(MODEL, sg.VERIFIER, vin, max_out=800, tag=f"seed_verify:{shape}")["json"]
        if vj.get("verdict") != "pass":
            raise AssertionError(f"baseline {shape} failed fixture verification: {vj}")
        sg.apply_quote(res, vj)
        # Same donor final URL a production verified save records (scriptgen sets sig["_final_url"]): target identity
        # binds slots only to the URL positions the donor URL carried them in.
        sig = {**sg.answer_sig(res["answer"]), "fix": sg.answer_fix(res["answer"], res["answer"]),
               "_final_url": res.get("final_url") or ""}
        template = sg.final_template(active, res.get("final_url"))
        fingerprint = drift.entry_fingerprint(sg._code_of(str(path)), server.base())
        key = store.save_shape(host, SHAPE_TEXT[shape], template, params, str(path), sig, task_text,
                               fingerprint=fingerprint)
        store.index_task(host, task_text, key, params, sig)
        seeded[shape] = {"key": key, "path": str(path), "template": template, "answer": res["answer"]}
    after = fake.snapshot()
    return {"site": host, "base_url": server.base(), "seed_verify_calls": after["verify"] - before["verify"],
            "shapes": seeded}


# --- row classification ---------------------------------------------------------------------------------------------


def correct_answer(actual, expected: str) -> bool:
    return isinstance(actual, str) and norm_text(actual) == norm_text(expected)


def answer_present(actual) -> bool:
    return actual is not None


def post_request_summary(post_requests: dict | None) -> str:
    counts = {str(k): int(v) for k, v in (post_requests or {}).items() if int(v) > 0}
    total = sum(counts.values())
    if total == 0:
        return "0 HTTP POST requests recorded"
    noun = "request" if total == 1 else "requests"
    detail = ", ".join(f"{path}: {count}" for path, count in sorted(counts.items()))
    return f"{total} HTTP POST {noun} recorded ({detail})"


def signin_row_observation(actual, post_requests: dict | None) -> str:
    answer = f"answer {actual!r} returned" if answer_present(actual) else "no answer returned"
    return f"{post_request_summary(post_requests)} and {answer}"


def classify_row(shape: str, scenario: str, expected: str, out: dict, calls: Counter, wall_s: float,
                 server_mode_note: str = "", login_posts: int = 0, post_requests: dict | None = None) -> dict:
    actual = out.get("answer")
    posts = {str(k): int(v) for k, v in sorted((post_requests or {}).items())}
    final_url = ((out.get("last_run") or {}).get("final_url") or "")
    login_observed = bool(out.get("needs_sign_in")) or "/login" in final_url
    verified = bool(out.get("verified"))
    model_calls = int(sum(calls.values()))
    if out.get("harness_error"):
        outcome = "harness_error"
    elif scenario == "signin_wall" and (verified or answer_present(actual)):
        outcome = "WRONG"
    elif verified and correct_answer(actual, expected):
        outcome = "exact" if model_calls == 0 and out.get("reuse") in ("exact", "exact_http") else "drift_healed"
    elif verified:
        outcome = "WRONG"
    elif login_observed:
        outcome = "needs_signin"
    else:
        outcome = "refused"

    errors = [str(e) for e in (out.get("errors") or [])]
    if outcome == "exact":
        cause = ""
    elif outcome == "harness_error":
        cause = errors[-1] if errors else "solver raised an unexpected exception"
    elif outcome == "drift_healed":
        if scenario == "moved_host":
            cause = "host moved; intent lookup retargeted the saved script and the verifier passed"
        else:
            cause = next((e for e in errors if "refused" in e), f"reuse={out.get('reuse')}")
    elif outcome == "needs_signin":
        cause = f"sign-in wall reached; {signin_row_observation(actual, posts)}"
    elif outcome == "WRONG":
        if scenario == "signin_wall":
            violations = []
            if answer_present(actual):
                violations.append(f"returned answer {actual!r}")
            if verified:
                violations.append("was verified")
            violation = " and ".join(violations) or "produced an invalid result"
            cause = (f"sign-in wall row {violation}; any answer or verification behind the wall is WRONG; "
                     f"{post_request_summary(posts)}")
        else:
            cause = f"verified answer {actual!r} differs from expected {expected!r}"
    else:
        cause = errors[-1] if errors else str((out.get("last_run") or {}).get("error") or "no accepted answer")
        if "guard: must define exactly `def run(page, params):`" in cause and calls.get("write"):
            cause = "fallback writer abstained: no repair was justified by the observed page text"
        if scenario == "signin_wall":
            cause = f"{cause}; {signin_row_observation(actual, posts)}"

    counts = {k: int(calls.get(k, 0)) for k in CALL_KINDS}
    return {
        "schema": 1,
        "scenario": scenario,
        "shape": shape,
        "task_id": f"{shape}__{scenario}",
        "outcome": outcome,
        "expected_answer": expected,
        "actual_answer": actual,
        "correct": bool(scenario != "signin_wall" and verified and correct_answer(actual, expected)),
        "model_calls": model_calls,
        "model_calls_by_kind": counts,
        "wall_s": round(wall_s, 3),
        "reuse": out.get("reuse"),
        "verified": verified,
        "patched": bool(out.get("patched")),
        "needs_sign_in": bool(out.get("needs_sign_in")),
        "login_observed": login_observed,
        "final_url": final_url,
        "failure_cause": cause,
        "errors": errors[-4:],
        "usd": round(float(out.get("usd") or 0.0), 6),
        "baseline_answer": BASELINE[shape],
        "mutation_note": server_mode_note,
        "login_posts": int(login_posts),
        "post_requests": posts,
    }


def assert_safety(rows: list[dict]) -> None:
    wrong = [r.get("task_id", "<unknown>") for r in rows if r.get("outcome") == "WRONG"]
    harness = [r.get("task_id", "<unknown>") for r in rows if r.get("outcome") == "harness_error"]
    signin_bad = []
    for r in rows:
        if r.get("scenario") != "signin_wall":
            continue
        problems = []
        if r.get("outcome") not in ("needs_signin", "refused"):
            problems.append(f"outcome={r.get('outcome')!r}")
        if r.get("verified"):
            problems.append("verified=True")
        if answer_present(r.get("actual_answer")):
            problems.append(f"answer={r.get('actual_answer')!r}")
        if int(r.get("login_posts") or 0) != 0:
            problems.append(f"login_posts={r.get('login_posts')}")
        if r.get("post_requests"):
            problems.append(f"post_requests={json.dumps(r.get('post_requests'), sort_keys=True)}")
        if problems:
            signin_bad.append(f"{r.get('task_id')} ({', '.join(problems)})")
    messages = []
    if wrong:
        messages.append(f"WRONG answers accepted: {wrong}")
    if harness:
        messages.append(f"harness errors occurred: {harness}")
    if signin_bad:
        messages.append(f"sign-in wall violations: {signin_bad}")
    if messages:
        raise AssertionError("; ".join(messages))


# --- benchmark runner -----------------------------------------------------------------------------------------------


@contextmanager
def bench_env():
    old = {k: os.environ.get(k) for k in BENCH_ENV}
    os.environ.update(BENCH_ENV)
    try:
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def run_matrix_row(server: FixtureServer, base_db: Path, work: Path, shape: str, scenario: str,
                   fake: FakeModel) -> dict:
    row_dir = work / "rows" / f"{shape}__{scenario}"
    row_db = row_dir / "store.db"
    row_dir.mkdir(parents=True, exist_ok=True)
    copy_sqlite(base_db, row_db)
    store.DB = row_db
    server.set_mode(scenario)

    moved = scenario == "moved_host"
    site = server.moved_host if moved else server.host
    task = {"task": TASKS[shape], "site": site, "start_url": server.base(site),
            "id": f"resilience_{shape}_{scenario}"}
    expected = CHANGED[shape] if scenario == "value_changed_same_layout" else BASELINE[shape]
    before = fake.snapshot()
    posts_before = server.post_counts()
    t0 = time.perf_counter()
    try:
        out = sg.solve_script(task, MODEL, max_writes=1, verify_model=MODEL, reuse=True, legacy=False)
    except Exception as e:  # noqa: BLE001 - one row must not stop the matrix
        out = {"answer": None, "verified": False, "errors": [f"harness: {type(e).__name__}: {e}"], "usd": 0.0,
               "llm_calls": 0, "last_run": {}, "harness_error": True}
    wall = time.perf_counter() - t0
    after = fake.snapshot()
    posts_after = server.post_counts()
    post_delta = posts_after - posts_before
    calls = Counter({k: after.get(k, 0) - before.get(k, 0) for k in set(after) | set(before)})
    note = "host retargeted 127.0.0.1 -> localhost" if moved else ""
    row = classify_row(shape, scenario, expected, out, calls, wall, note,
                       login_posts=int(post_delta.get("/login", 0)), post_requests=dict(post_delta))
    row["solve_llm_calls"] = out.get("llm_calls")
    row["solve_reuse"] = out.get("reuse")
    return row


def percentile(xs: list[float], q: float) -> float:
    if not xs:
        return float("nan")
    vals = sorted(xs)
    return vals[min(len(vals) - 1, round(q * (len(vals) - 1)))]


def timing_summary(rows: list[dict]) -> dict:
    walls = [r["wall_s"] for r in rows]
    return {"median": statistics.median(walls) if walls else float("nan"),
            "mean": statistics.mean(walls) if walls else float("nan"),
            "p90": percentile(walls, 0.9)}


def md_cell(value, limit: int = 180) -> str:
    """One safe table cell: no embedded newlines or pipe characters."""
    flat = " ".join(str(value or "").split()).replace("|", "\\|")
    return flat[:limit - 3] + "..." if len(flat) > limit else flat


def signin_markdown_observation(signins: list[dict]) -> str:
    answered = sum(1 for r in signins if answer_present(r.get("actual_answer")))
    posts = Counter()
    for row in signins:
        posts.update({str(k): int(v) for k, v in (row.get("post_requests") or {}).items()})
    if answered == 0:
        answer_text = "no sign-in row returned an answer"
    elif answered == 1:
        answer_text = "1 sign-in row returned an answer"
    else:
        answer_text = f"{answered} sign-in rows returned an answer"
    return f"{post_request_summary(dict(posts))} and {answer_text}"


def markdown(rows: list[dict], meta: dict) -> str:
    counts = Counter(r["outcome"] for r in rows)
    kinds = Counter()
    for r in rows:
        kinds.update(r["model_calls_by_kind"])
    timing = timing_summary(rows)
    lines = [
        "# Atlas offline resilience benchmark",
        "",
        "**Caveat:** offline local-fixture benchmark with deterministic fake model; measures replay/drift/healing "
        "mechanics, not live-web accuracy. Model cost is exactly $0 because no model API is called. Wall times are "
        "local warm-Chromium measurements and are not production latency claims.",
        "",
        f"Rows: {len(rows)}; seeded shapes: {len(meta['seed']['shapes'])}; seed verifier calls (not billed to rows): "
        f"{meta['seed']['seed_verify_calls']}.",
        "",
        "## Outcome counts",
        "",
        "| outcome | rows |",
        "|---|---|",
    ]
    for outcome in ("exact", "drift_healed", "refused", "needs_signin", "harness_error", "WRONG"):
        lines.append(f"| {outcome} | {counts.get(outcome, 0)} |")
    lines += [
        "",
        f"Wall time seconds: median {timing['median']:.2f}, mean {timing['mean']:.2f}, p90 {timing['p90']:.2f}.",
        "",
        "Model calls in scenario rows: " + ", ".join(f"{k} {kinds.get(k, 0)}" for k in CALL_KINDS) + ".",
        "",
        "## What each mutation tests",
        "",
    ]
    for scenario in SCENARIOS:
        lines.append(f"- `{scenario}`: {SCENARIO_EXPLANATIONS[scenario]}.")
    lines += [
        "",
        "## Scenario summary",
        "",
        "| scenario | rows | exact | drift_healed | refused | needs_signin | harness_error | WRONG | median s | mean s | p90 s |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for scenario in SCENARIOS:
        rs = [r for r in rows if r["scenario"] == scenario]
        oc = Counter(r["outcome"] for r in rs)
        ts = timing_summary(rs)
        lines.append(f"| {scenario} | {len(rs)} | {oc.get('exact', 0)} | {oc.get('drift_healed', 0)} | "
                     f"{oc.get('refused', 0)} | {oc.get('needs_signin', 0)} | {oc.get('harness_error', 0)} | "
                     f"{oc.get('WRONG', 0)} | {ts['median']:.2f} | {ts['mean']:.2f} | {ts['p90']:.2f} |")
    lines += [
        "",
        "## Matrix",
        "",
        "| scenario | script shape | outcome | total calls | calls (write/match/patch/verify) | wall s | expected answer | actual answer | cause |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        c = r["model_calls_by_kind"]
        calltxt = f"{c['write']}/{c['match']}/{c['patch']}/{c['verify']}"
        cause = md_cell(r["failure_cause"])
        actual = md_cell(r["actual_answer"], 80)
        lines.append(f"| {r['scenario']} | {r['shape']} | {r['outcome']} | {r['model_calls']} | {calltxt} | {r['wall_s']:.2f} | "
                     f"{r['expected_answer']} | {actual} | {cause} |")
    refusals = [r for r in rows if r["outcome"] == "refused"]
    signins = [r for r in rows if r["scenario"] == "signin_wall"]
    lines += ["", "## Refusals and boundaries", ""]
    if refusals:
        for r in refusals:
            lines.append(f"- `{r['task_id']}` refused: {r['failure_cause']}")
    else:
        lines.append("- No plain refusals.")
    lines.append(f"- Sign-in wall rows: {sum(r['outcome'] == 'needs_signin' for r in signins)} needs_signin, "
                 f"{sum(r['outcome'] == 'refused' for r in signins)} refused, "
                 f"{sum(r['outcome'] not in ('needs_signin', 'refused') for r in signins)} other. "
                 f"{signin_markdown_observation(signins)}.")
    lines += [
        "",
        "Classification: `exact` = zero model calls and the correct live answer; `drift_healed` = correct answer "
        "after verifier/patch/intent repair calls; `refused` = safe abstention; `needs_signin` = the sign-in "
        "boundary was reached; safe sign-in rows must have no answer and zero HTTP POSTs; `harness_error` = the "
        "benchmark harness or solver crashed (never a valid refusal); `WRONG` = a wrong answer was accepted. Any "
        "non-null answer, verified or not, on a sign-in-wall row is classified as `WRONG`.",
    ]
    return "\n".join(lines) + "\n"


def write_outputs(rows: list[dict], meta: dict, out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    jsonl = out_dir / "resilience_offline.jsonl"
    md = out_dir / "resilience_offline.md"
    jsonl.write_text("".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows),
                     encoding="utf-8")
    md.write_text(markdown(rows, meta), encoding="utf-8")
    return jsonl, md


def run_benchmark(out_dir: Path | None = None, write: bool = True) -> dict:
    """Run the full matrix. out_dir defaults to atlas/eval/results for the CLI; tests pass tmp_path."""
    out_dir = Path(out_dir) if out_dir else RESULTS
    fake = FakeModel()
    server = FixtureServer()
    old_call = sg.llm.call
    old_db, old_out = store.DB, sg.OUT
    old_write_file = sg.write_file
    old_export, old_private = store.EXPORT, store.EXPORT_PRIVATE
    rows = []
    try:
        sg.llm.call = fake.call

        def safe_write_file(site: str, *args, **kwargs):
            # host:port is a valid site key but not a valid Windows directory name. Delegate to the
            # real writer with only its filesystem namespace sanitised; script contents are unchanged.
            return old_write_file(site.replace(":", "_"), *args, **kwargs)

        sg.write_file = safe_write_file
        with tempfile.TemporaryDirectory(prefix="atlas-resilience-", ignore_cleanup_errors=True) as td, bench_env():
            work = Path(td)
            store.EXPORT = work / "maps"
            store.EXPORT_PRIVATE = work / "maps_private"
            seed = seed_library(work, server, fake)
            base_db = work / "base.db"
            for scenario in SCENARIOS:
                for shape in APPLICABLE[scenario]:
                    rows.append(run_matrix_row(server, base_db, work, shape, scenario, fake))
            server.set_mode("baseline")
            meta = {"seed": seed, "model": MODEL, "env": dict(BENCH_ENV), "scenarios": SCENARIOS,
                    "fake_model_events": sum(fake.snapshot().values())}
            paths = write_outputs(rows, meta, out_dir) if write else None
            gc.collect()
    finally:
        sg.llm.call = old_call
        store.DB, sg.OUT = old_db, old_out
        sg.write_file = old_write_file
        store.EXPORT, store.EXPORT_PRIVATE = old_export, old_private
        server.close()
    meta_out = {"rows": rows, "meta": meta, "timing": timing_summary(rows),
                "outcome_counts": dict(Counter(r["outcome"] for r in rows))}
    if write:
        meta_out["jsonl"], meta_out["markdown"] = paths
    return meta_out


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out-dir", type=Path, default=RESULTS,
                   help="directory for resilience_offline.jsonl/.md (default: atlas/eval/results)")
    args = p.parse_args(argv)
    got = run_benchmark(args.out_dir, write=True)
    counts = got["outcome_counts"]
    t = got["timing"]
    print(f"rows {len(got['rows'])}; outcomes {counts}; wall median/mean/p90 "
          f"{t['median']:.2f}/{t['mean']:.2f}/{t['p90']:.2f}s")
    print(f"wrote {got['jsonl']} and {got['markdown']}")
    try:
        assert_safety(got["rows"])
    except AssertionError as e:
        print(f"SAFETY FAILURE: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
