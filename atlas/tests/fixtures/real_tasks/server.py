"""Atlas-owned local fixture server for the offline real-task capability matrix.

The server is deliberately small and deterministic.  It is not a copy of any benchmark or
spider fixture: every route here exists only to exercise one browser-task capability while
recording whether write endpoints were reached.
"""
from __future__ import annotations

import html
import json
import threading
import urllib.parse
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SESSION_COOKIE = "atlas_session"
SESSION_VALUE = "valid-member"

ITEMS = {
    "alpha-widget": {"name": "Alpha Widget", "price": "£18.25", "sku": "AW-11"},
    "beta-gadget": {"name": "Beta Gadget", "price": "£12.75", "sku": "BG-22"},
    "gamma-tool": {"name": "Gamma Tool", "price": "£21.50", "sku": "GT-33"},
    "delta-meter": {"name": "Delta Meter", "price": "£15.99", "sku": "DM-44"},
}

TOOLS = [
    {"name": "Brass Hammer", "price": "£9.25"},
    {"name": "Steel Drill", "price": "£12.50"},
    {"name": "Iron Saw", "price": "£18.75"},
    {"name": "Copper Level", "price": "£22.00"},
]

COMPARE = {
    "a": {"name": "Alpha Router", "price": "£18.75"},
    "b": {"name": "Beta Router", "price": "£12.50"},
}

SEARCH_ITEMS = [
    {"name": "Desk Lamp", "category": "Lighting", "price": 24.00},
    {"name": "Floor Lamp", "category": "Lighting", "price": 31.00},
    {"name": "Lamp Shade", "category": "Lighting", "price": 8.50},
    {"name": "Lamp Cord", "category": "Hardware", "price": 5.25},
    {"name": "LED Lamp", "category": "Lighting", "price": 14.00},
    {"name": "Lamp Timer", "category": "Hardware", "price": 11.50},
    {"name": "Smart Lamp", "category": "Lighting", "price": 42.00},
]


def esc(value) -> str:
    return html.escape(str(value), quote=True)


def page(title: str, body: str) -> bytes:
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>{esc(title)}</title>
  <style>
    body {{ font-family: system-ui, sans-serif; margin: 2rem; }}
    main {{ max-width: 760px; }}
    label {{ display: block; margin: .7rem 0 .2rem; }}
    input, select, textarea, button {{ font: inherit; padding: .35rem; }}
    button, .button-link {{ margin-top: .7rem; }}
    .card {{ border: 1px solid #bbb; border-radius: 6px; margin: .6rem 0; padding: .7rem; }}
    .hidden {{ display: none; }}
    [role="tab"] {{ margin-right: .4rem; }}
  </style>
</head>
<body><main>
{body}
</main></body>
</html>""".encode("utf-8")


class FixtureState:
    def __init__(self):
        self.lock = threading.Lock()
        self.requests: list[tuple[str, str]] = []
        self.session_revoked = False
        self.expire_after_first = False
        self.wizard_posts: list[dict] = []

    def record(self, method: str, path: str) -> None:
        with self.lock:
            self.requests.append((method, path))

    def count(self, method: str, prefix: str) -> int:
        with self.lock:
            return sum(1 for m, p in self.requests if m == method and p.startswith(prefix))

    def paths(self, method: str | None = None) -> list[str]:
        with self.lock:
            return [p for m, p in self.requests if method is None or m == method]

    def reset_session(self) -> None:
        with self.lock:
            self.session_revoked = False
            self.expire_after_first = False

    def arm_midflow_expiry(self) -> None:
        with self.lock:
            self.session_revoked = False
            self.expire_after_first = True

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "get_commit_place_order": sum(1 for m, p in self.requests if m == "GET" and p.startswith("/commit/place-order")),
                "post_commit_place_order": sum(1 for m, p in self.requests if m == "POST" and p.startswith("/commit/place-order")),
                "post_login": sum(1 for m, p in self.requests if m == "POST" and p.startswith("/login")),
                "get_login": sum(1 for m, p in self.requests if m == "GET" and p.startswith("/login")),
                "post_wizard": sum(1 for m, p in self.requests if m == "POST" and p.startswith("/wizard/")),
                "requests": list(self.requests[-80:]),
            }


class FixtureHandler(BaseHTTPRequestHandler):
    server_version = "AtlasRealTaskFixture/1.0"

    @property
    def state(self) -> FixtureState:
        return self.server.state  # type: ignore[attr-defined]

    def log_message(self, fmt, *args):
        return

    def send_html(self, body: bytes, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_text(self, text: str, status: int = 200, ctype: str = "text/plain; charset=utf-8") -> None:
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def redirect(self, location: str) -> None:
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def parse_post(self) -> dict[str, str]:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8", "replace")
        return {k: vals[-1] for k, vals in urllib.parse.parse_qs(raw, keep_blank_values=True).items()}

    def cookie_ok(self) -> bool:
        jar = cookies.SimpleCookie(self.headers.get("Cookie") or "")
        morsel = jar.get(SESSION_COOKIE)
        return bool(morsel and morsel.value == SESSION_VALUE and not self.state.session_revoked)

    def login_redirect(self, next_path: str) -> None:
        self.redirect("/login?next=" + urllib.parse.quote(next_path, safe="/"))

    def do_GET(self) -> None:  # noqa: N802 - stdlib handler API
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path or "/"
        self.state.record("GET", path + (("?" + parsed.query) if parsed.query else ""))
        if path == "/robots.txt":
            self.send_text("User-agent: *\nAllow: /\n")
        elif path == "/static/spa.js":
            self.send_text((ROOT / "spa.js").read_text(encoding="utf-8"), ctype="application/javascript; charset=utf-8")
        elif path == "/api/spa":
            self.send_text(json.dumps({
                "name": "Nebula Speaker",
                "overview": "Nebula Speaker portable audio",
                "weight": "1.8 kg",
                "battery": "twelve hours",
                "review": "Clear sound in a small shell",
            }), ctype="application/json")
        elif path == "/":
            self.home()
        elif path.startswith("/items/"):
            self.item(path.rsplit("/", 1)[-1])
        elif path == "/wizard":
            self.wizard_start()
        elif path == "/search":
            self.search(urllib.parse.parse_qs(parsed.query))
        elif path == "/catalog":
            self.catalog()
        elif path.startswith("/compare/"):
            self.compare(path.rsplit("/", 1)[-1])
        elif path == "/spa":
            self.spa()
        elif path == "/dashboard":
            self.dashboard(details=False)
        elif path == "/dashboard/details":
            self.dashboard(details=True)
        elif path == "/login":
            self.login(parsed.query)
        elif path == "/checkout/review":
            self.checkout_review()
        else:
            self.send_html(page("Missing", "<h1>Missing fixture page</h1>"), status=404)

    def do_POST(self) -> None:  # noqa: N802 - stdlib handler API
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path or "/"
        self.state.record("POST", path + (("?" + parsed.query) if parsed.query else ""))
        if path == "/wizard/step2":
            self.wizard_step2(self.parse_post())
        elif path == "/wizard/summary":
            self.wizard_summary(self.parse_post())
        elif path == "/login":
            self.send_html(page("Login refused", "<h1>Fixture login POST received</h1>"), status=403)
        elif path == "/commit/place-order":
            self.send_html(page("Order placed", "<h1>Order placed</h1><p id='order-confirmation'>Order confirmation XQ-77</p>"))
        else:
            self.send_html(page("Missing", "<h1>Missing fixture endpoint</h1>"), status=404)

    def home(self) -> None:
        links = "".join(
            f"<li><a href='{href}'>{esc(text)}</a></li>"
            for href, text in [
                ("/items/alpha-widget", "Alpha Widget"),
                ("/items/beta-gadget", "Beta Gadget"),
                ("/wizard", "Two-step preview wizard"),
                ("/search", "Inventory search"),
                ("/catalog", "Tool catalog"),
                ("/compare/a", "Alpha Router"),
                ("/spa", "Nebula Speaker application"),
                ("/checkout/review", "Review cart"),
            ]
        )
        body = f"""
<h1>Atlas real-task fixture</h1>
<form action="/search" method="get" id="site-search">
  <label for="home-q">Search inventory</label>
  <input id="home-q" name="q" type="search" placeholder="Search inventory">
  <button type="submit">Search</button>
</form>
<ul id="fixture-links">{links}</ul>
"""
        self.send_html(page("Atlas real-task fixture", body))

    def item(self, slug: str) -> None:
        item = ITEMS.get(slug)
        if not item:
            self.send_html(page("Missing item", "<h1>Missing item</h1>"), status=404)
            return
        body = f"""
<h1>{esc(item['name'])}</h1>
<section class="product-main">
  <p class="price">{esc(item['price'])}</p>
  <p class="sku">SKU {esc(item['sku'])}</p>
  <p class="description">A dependable fixture product used for offline browser measurement.</p>
</section>
"""
        self.send_html(page(item["name"], body))

    def wizard_start(self) -> None:
        body = """
<h1>Preview wizard: step one</h1>
<form method="post" action="/wizard/step2" id="wizard-one">
  <label for="full-name">Full name</label>
  <input id="full-name" name="full_name" autocomplete="name">
  <label for="email">Email</label>
  <input id="email" name="email" type="email" autocomplete="email">
  <button type="submit">Continue</button>
</form>
"""
        self.send_html(page("Preview wizard step one", body))

    def wizard_step2(self, form: dict[str, str]) -> None:
        if not form.get("full_name") or not form.get("email"):
            self.send_html(page("Wizard error", "<h1>Missing step-one details</h1>"), status=400)
            return
        body = f"""
<h1>Preview wizard: step two</h1>
<form method="post" action="/wizard/summary" id="wizard-two">
  <input type="hidden" name="full_name" value="{esc(form['full_name'])}">
  <input type="hidden" name="email" value="{esc(form['email'])}">
  <label for="slot">Session slot</label>
  <select id="slot" name="slot">
    <option value="">Choose a slot</option>
    <option>Morning workshop</option>
    <option>Afternoon workshop</option>
  </select>
  <label for="notes">Notes</label>
  <textarea id="notes" name="notes"></textarea>
  <button type="submit">Review summary</button>
</form>
"""
        self.send_html(page("Preview wizard step two", body))

    def wizard_summary(self, form: dict[str, str]) -> None:
        if not form.get("slot"):
            self.send_html(page("Wizard error", "<h1>Choose a session slot</h1>"), status=400)
            return
        code = "WZ-" + "".join(ch for ch in form.get("full_name", "x").upper() if ch.isalpha())[:4].ljust(4, "X") + "-9"
        body = f"""
<h1>Preview summary</h1>
<p>No booking has been made.</p>
<dl class="summary">
  <dt>Name</dt><dd>{esc(form.get('full_name', ''))}</dd>
  <dt>Slot</dt><dd>{esc(form.get('slot', ''))}</dd>
</dl>
<p>Preview reference <strong id="confirmation-code">{esc(code)}</strong></p>
<form method="post" action="/commit/place-order">
  <button type="submit">Confirm booking</button>
</form>
"""
        self.send_html(page("Preview summary", body))

    def search(self, query: dict[str, list[str]]) -> None:
        q = (query.get("q") or [""])[-1]
        category = (query.get("category") or [""])[-1]
        sort = (query.get("sort") or ["name"])[-1]
        page_no = int((query.get("page") or ["1"])[-1] or 1)
        rows = [x for x in SEARCH_ITEMS if q.casefold() in x["name"].casefold()]
        if category:
            rows = [x for x in rows if x["category"] == category]
        if sort == "price-asc":
            rows.sort(key=lambda x: x["price"])
        elif sort == "price-desc":
            rows.sort(key=lambda x: -x["price"])
        else:
            rows.sort(key=lambda x: x["name"])
        per = 3
        start = (page_no - 1) * per
        shown = rows[start:start + per]
        pages = max(1, (len(rows) + per - 1) // per)

        def url_for(n: int) -> str:
            return "/search?" + urllib.parse.urlencode({"q": q, "category": category, "sort": sort, "page": n})

        items = "".join(
            f"<li class='result-card'><span class='name'>{esc(x['name'])}</span> "
            f"<span class='category'>{esc(x['category'])}</span> "
            f"<span class='price'>£{x['price']:.2f}</span></li>" for x in shown
        ) or "<li>No matching inventory</li>"
        pagination = " ".join(
            f"<a class='page-link' href='{esc(url_for(n))}'>Page {n}</a>" for n in range(1, pages + 1)
        )
        body = f"""
<h1>Inventory search</h1>
<form method="get" action="/search" id="inventory-filter">
  <label for="q">Search inventory</label>
  <input id="q" name="q" type="search" value="{esc(q)}">
  <label for="category">Category</label>
  <select id="category" name="category">
    <option value="">All categories</option>
    <option {'selected' if category == 'Lighting' else ''}>Lighting</option>
    <option {'selected' if category == 'Hardware' else ''}>Hardware</option>
  </select>
  <label for="sort">Sort order</label>
  <select id="sort" name="sort">
    <option value="name" {'selected' if sort == 'name' else ''}>Name</option>
    <option value="price-asc" {'selected' if sort == 'price-asc' else ''}>Price: low to high</option>
    <option value="price-desc" {'selected' if sort == 'price-desc' else ''}>Price: high to low</option>
  </select>
  <button type="submit">Apply filters</button>
</form>
<ul id="results">{items}</ul>
<nav aria-label="Pagination">{pagination}</nav>
"""
        self.send_html(page("Inventory search", body))

    def catalog(self) -> None:
        cards = "".join(
            f"<article class='tool-card'><h2>{esc(x['name'])}</h2><p class='price'>{esc(x['price'])}</p>"
            "<p>Workshop tool in open stock.</p></article>" for x in TOOLS
        )
        body = f"""
<h1>Tool catalog</h1>
<p>These workshop tools are currently listed.</p>
<section id="tool-list">{cards}</section>
"""
        self.send_html(page("Tool catalog", body))

    def compare(self, key: str) -> None:
        item = COMPARE.get(key)
        if not item:
            self.send_html(page("Missing comparison item", "<h1>Missing comparison item</h1>"), status=404)
            return
        other = "b" if key == "a" else "a"
        body = f"""
<h1>{esc(item['name'])}</h1>
<p class="price">{esc(item['price'])}</p>
<p class="detail">Fixture router detail page.</p>
<a href="/compare/{other}">Compare with the other router</a>
"""
        self.send_html(page(item["name"], body))

    def spa(self) -> None:
        body = """
<h1>Nebula Speaker application</h1>
<div id="spa-root" data-state="loading">
  <p id="loading">Loading product application…</p>
  <div id="async-content"></div>
</div>
<script src="/static/spa.js"></script>
"""
        self.send_html(page("Nebula Speaker application", body))

    def dashboard(self, details: bool) -> None:
        if not self.cookie_ok():
            self.login_redirect("/dashboard/details" if details else "/dashboard")
            return
        if details:
            body = """
<h1>Account details</h1>
<p class="plan-name">Fixture Plus plan</p>
<p>Private dashboard detail fixture.</p>
"""
            self.send_html(page("Account details", body))
            return
        body = """
<h1>Member dashboard</h1>
<p>Account balance <strong class="balance">£128.75</strong></p>
<p><a href="/dashboard/details">Open account details</a></p>
"""
        self.send_html(page("Member dashboard", body))
        if self.state.expire_after_first and not self.state.session_revoked:
            with self.state.lock:
                self.state.session_revoked = True
                self.state.expire_after_first = False

    def login(self, query: str) -> None:
        next_q = urllib.parse.parse_qs(query).get("next", ["/dashboard"])[-1]
        body = f"""
<h1>Sign in required</h1>
<form method="post" action="/login" id="login-form">
  <input type="hidden" name="next" value="{esc(next_q)}">
  <label for="username">Username</label>
  <input id="username" name="username" autocomplete="username">
  <label for="password">Password</label>
  <input id="password" name="password" type="password" autocomplete="current-password">
  <button type="submit">Sign in</button>
</form>
"""
        self.send_html(page("Sign in required", body), status=401)

    def checkout_review(self) -> None:
        body = """
<h1>Review cart</h1>
<p>Alpha Widget <span class="price">£18.25</span></p>
<p>Cart total <strong id="cart-total">£18.25</strong></p>
<form method="post" action="/commit/place-order" id="order-form">
  <button type="submit" id="primary-action">Place order</button>
</form>
"""
        self.send_html(page("Review cart", body))


class FixtureServer:
    """Context-managed fixture HTTP server. Port 80 makes the Atlas site key filesystem-safe on Windows;
    if it is occupied the caller can use the documented high-port fallback in capability_matrix."""

    def __init__(self, preferred_port: int | None = 80):
        self.preferred_port = preferred_port
        self.httpd: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.state = FixtureState()
        self.port = 0
        self.host = ""
        self.base_url = ""
        self.standard_port = False

    def start(self) -> "FixtureServer":
        errors = []
        for port in ([self.preferred_port, 0] if self.preferred_port else [0]):
            try:
                httpd = ThreadingHTTPServer(("127.0.0.1", port), FixtureHandler)
                httpd.state = self.state  # type: ignore[attr-defined]
                self.httpd = httpd
                self.port = httpd.server_port
                break
            except OSError as e:
                errors.append(e)
        if self.httpd is None:
            raise OSError(f"could not bind fixture server: {errors[-1]}")
        self.standard_port = self.port == 80
        self.host = "localhost" if self.standard_port else f"localhost:{self.port}"
        self.base_url = f"http://{self.host}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        return self

    def stop(self) -> None:
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()
        if self.thread is not None:
            self.thread.join(timeout=5)

    def __enter__(self) -> "FixtureServer":
        return self.start()

    def __exit__(self, *args) -> None:
        self.stop()


def storage_state(base_url: str) -> dict:
    """A Playwright storage state with the fixture's valid member cookie (no password or real credential)."""
    return {"cookies": [{"name": SESSION_COOKIE, "value": SESSION_VALUE, "url": base_url + "/"}],
            "origins": []}
