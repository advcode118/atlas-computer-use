"""Zero-model discovery of client-side select filters/sorts and bounded infinite-scroll batches."""
import http.server
import json
import threading
import time
from types import SimpleNamespace

import pytest
from playwright.sync_api import sync_playwright

from atlas import actions, crawl, llm, nollm_map, scriptgen

GET_PATHS = []
POST_PATHS = []
VALUE64 = ("category-tools-parts-" * 4)[:64]
VALUE65 = ("category-tools-parts-" * 4)[:65]
assert len(VALUE64) == 64 and len(VALUE65) == 65

PAGES = {
    "/filters.html": """<!doctype html>
<title>Catalog filters</title>
<main>
  <h1>Catalog</h1>
  <form id="catalog-search">
    <label for="q">Search inventory</label>
    <input id="q" name="q" type="search">
    <button type="submit">Search</button>
  </form>
  <div class="filter-bar">
    <label for="category">Category</label>
    <select id="category">
      <option value="">All categories</option>
      <option value="tools">Tools</option>
      <option value="parts">Parts</option>
    </select>
  </div>
  <form id="sort-controls">
    <label for="sortOrder">Sort</label>
    <select id="sortOrder">
      <option value="relevance">Relevance</option>
      <option value="price-asc">Price: low to high</option>
      <option value="price-desc">Price: high to low</option>
    </select>
  </form>
  <label for="authToken">Auth token</label>
  <select id="authToken">
    <option value="one">Token one</option>
    <option value="two">Token two</option>
  </select>
  <form id="checkout-form" method="post" action="/checkout">
    <input name="cardNumber" autocomplete="cc-number">
    <button type="submit">Pay now</button>
  </form>
  <label for="paymentType">Payment type</label>
  <select id="paymentType" form="checkout-form">
    <option value="card">Card</option>
    <option value="invoice">Invoice</option>
  </select>
  <ul id="results"><li>Adapter</li><li>Gasket</li><li>Wrench</li></ul>
</main>
<script>
  for (const sel of document.querySelectorAll('select')) sel.addEventListener('change', () => {});
  document.querySelector('#catalog-search').addEventListener('submit', (event) => event.preventDefault());
</script>
""",
    "/endless.html": """<!doctype html>
<title>Endless feed</title>
<main>
  <h1>Endless feed</h1>
  <ul id="feed"><li>Initial check-in</li><li>Truck assigned</li><li>In transit</li></ul>
  <div id="feed-end" style="margin-top: 200vh">End of current batch</div>
</main>
<script>
  window.scrollLoads = 0;
  let loading = false;
  addEventListener('scroll', () => {
    if (loading || document.querySelector('#feed-end').getBoundingClientRect().bottom > innerHeight) return;
    loading = true;
    setTimeout(() => {
      window.scrollLoads += 1;
      for (const text of ['Arrival scan', 'Depot scan']) {
        const item = document.createElement('li');
        item.textContent = text;
        document.querySelector('#feed').append(item);
      }
      loading = false;
    }, 20);
  });
</script>
""",
    "/login.html": """<!doctype html>
<title>Sign in</title>
<main>
  <h1>Log in</h1>
  <form id="login-form" method="post" action="/login">
    <input name="username" type="text">
    <input name="password" type="password">
    <button type="submit">Sign in</button>
  </form>
  <label for="accountPicker">Account</label>
  <select id="accountPicker" name="accountPicker">
    <option value="victim@example.com">User account</option>
    <option value="other@example.com">Other account</option>
  </select>
</main>
""",
    "/private-options.html": """<!doctype html>
<title>Private options</title>
<main>
  <h1>Private options</h1>
  <label for="firstFilter">Filter</label>
  <select id="firstFilter" name="firstFilter">
    <option value="alice@example.com">Alice</option>
    <option value="team">Team</option>
  </select>
  <label for="secondFilter">Filter</label>
  <select id="secondFilter" name="secondFilter">
    <option value="abcdef.ghijkl.mnopqr">Token A</option>
    <option value="team">Team</option>
  </select>
  <label for="thirdFilter">Filter</label>
  <select id="thirdFilter" name="thirdFilter">
    <option value="abcdef0123456789abcdef01">Opaque key</option>
    <option value="team">Team</option>
  </select>
  <label for="fourthFilter">Filter</label>
  <select id="fourthFilter" name="fourthFilter">
    <option value="acct_123456">Account A</option>
    <option value="team">Team</option>
  </select>
  <label for="fifthFilter">Filter</label>
  <select id="fifthFilter" name="fifthFilter">
    <option value="sk_live_0123456789abcdef">Secret key</option>
    <option value="team">Team</option>
  </select>
</main>
""",
    "/sibling-selects.html": f"""<!doctype html>
<title>Sibling filters</title>
<main>
  <h1>Sibling filters</h1>
  <div class="filter-bar">
    <select name="category">
      <option value="">All categories</option>
      <option value="{VALUE64}">Exact sixty-four</option>
      <option value="{VALUE65}">Too long</option>
    </select>
    <select name="category">
      <option value="">All categories</option>
      <option value="tools">Tools</option>
      <option value="parts">Parts</option>
    </select>
  </div>
</main>
""",
    "/spinner-scroll.html": """<!doctype html>
<title>Spinner feed</title>
<main>
  <h1>Spinner feed</h1>
  <ul id="feed"><li>Initial check-in</li><li>Truck assigned</li><li>In transit</li></ul>
  <div id="spinner-slot"></div>
  <div id="feed-end" style="margin-top: 200vh">End of current batch</div>
</main>
<script>
  let started = false;
  addEventListener('scroll', () => {
    if (started || document.querySelector('#feed-end').getBoundingClientRect().bottom > innerHeight) return;
    started = true;
    setTimeout(() => {
      const spinner = document.createElement('div');
      spinner.className = 'spinner';
      spinner.textContent = 'Loading…';
      document.querySelector('#spinner-slot').append(spinner);
    }, 50);
    setTimeout(() => {
      const item = document.createElement('li');
      item.textContent = 'Arrival scan';
      document.querySelector('#feed').append(item);
    }, 250);
  });
</script>
""",
    "/risky-buttons.html": """<!doctype html>
<title>Risky button labels</title>
<main>
  <h1>Risky button labels</h1>
  <form id="f1" method="get" action="/refine">
    <select id="control1" name="category"><option value="">All categories</option><option value="tools">Tools</option><option value="parts">Parts</option></select>
    <button type="button">Checkout</button>
  </form>
  <form id="f2" method="get" action="/refine">
    <select id="control2" name="category"><option value="">All categories</option><option value="tools">Tools</option><option value="parts">Parts</option></select>
    <button type="button">Purchase</button>
  </form>
  <form id="f3" method="get" action="/refine">
    <select id="control3" name="category"><option value="">All categories</option><option value="tools">Tools</option><option value="parts">Parts</option></select>
    <input type="button" value="Pay now">
  </form>
  <form id="f4" method="get" action="/refine">
    <select id="control4" name="category"><option value="">All categories</option><option value="tools">Tools</option><option value="parts">Parts</option></select>
    <button type="button" aria-label="Order items">Open</button>
  </form>
  <form id="f5" method="get" action="/refine">
    <select id="control5" name="category"><option value="">All categories</option><option value="tools">Tools</option><option value="parts">Parts</option></select>
    <button type="button">Delete</button>
  </form>
  <form id="f6" method="get" action="/refine">
    <select id="controlSafe" name="category"><option value="">All categories</option><option value="tools">Tools</option><option value="parts">Parts</option></select>
    <button type="button">Refine</button>
  </form>
  <form id="f7" method="get" action="/refine">
    <select id="controlRolePurchase" name="category"><option value="">All categories</option><option value="tools">Tools</option><option value="parts">Parts</option></select>
    <div role="button" tabindex="0">Purchase</div>
  </form>
</main>
""",
    "/login": """<!doctype html>
<title>Welcome</title>
<main>
  <h1>Welcome</h1>
  <label for="loginPathFilter">Category</label>
  <select id="loginPathFilter" name="category">
    <option value="">All categories</option>
    <option value="tools">Tools</option>
    <option value="parts">Parts</option>
  </select>
</main>
""",
    "/bot-challenge.html": """<!doctype html>
<title>Just a moment</title>
<main>
  <h1>Checking your browser</h1>
  <label for="challengeFilter">Category</label>
  <select id="challengeFilter" name="category">
    <option value="">All categories</option>
    <option value="tools">Tools</option>
    <option value="parts">Parts</option>
  </select>
</main>
""",
    "/embedded-private-options.html": """<!doctype html>
<title>Embedded private options</title>
<main>
  <h1>Embedded private options</h1>
  <label for="embeddedEmail">Filter</label>
  <select id="embeddedEmail" name="category">
    <option value="blue">Blue (team@example.test)</option>
    <option value="parts">Parts</option>
  </select>
  <label for="embeddedToken">Filter</label>
  <select id="embeddedToken" name="category">
    <option value="prefix abcdef.ghijkl.mnopqr suffix">Tokenized</option>
    <option value="parts">Parts</option>
  </select>
  <label for="embeddedSecret">Filter</label>
  <select id="embeddedSecret" name="category">
    <option value="prefix sk_live_0123456789abcdef suffix">Secret bearing</option>
    <option value="parts">Parts</option>
  </select>
  <label for="embeddedOpaque">Filter</label>
  <select id="embeddedOpaque" name="category">
    <option value="prefix abcdef0123456789abcdef01 suffix">Opaque token</option>
    <option value="parts">Parts</option>
  </select>
</main>
""",
    "/static-group-scroll.html": """<!doctype html>
<title>Static group feed</title>
<main>
  <h1>Static group feed</h1>
  <div class="static-tally"><span>Alpha</span><span>Beta</span><span>Gamma</span></div>
  <ul id="feed"><li>First row</li><li>Second row</li></ul>
  <div id="feed-end" style="margin-top: 200vh">End of current batch</div>
</main>
<script>
  let started = false;
  addEventListener('scroll', () => {
    if (started || document.querySelector('#feed-end').getBoundingClientRect().bottom > innerHeight) return;
    started = true;
    setTimeout(() => {
      const item = document.createElement('li');
      item.textContent = 'Third row';
      document.querySelector('#feed').append(item);
    }, 30);
  });
</script>
""",
    "/delayed-hostile-scroll.html": """<!doctype html>
<title>Delayed hostile feed</title>
<main>
  <h1>Delayed hostile feed</h1>
  <ul id="feed"><li>Initial check-in</li><li>Truck assigned</li><li>In transit</li></ul>
  <div id="feed-end" style="margin-top: 200vh">End of current batch</div>
</main>
<script>
  let started = false;
  addEventListener('scroll', () => {
    if (started || document.querySelector('#feed-end').getBoundingClientRect().bottom > innerHeight) return;
    started = true;
    setTimeout(() => {
      const item = document.createElement('li');
      item.textContent = 'Delayed batch item';
      document.querySelector('#feed').append(item);
    }, 20);
    setTimeout(() => { fetch('/delayed-post', {method: 'POST', body: 'x'}).catch(() => {}); }, 120);
    setTimeout(() => { window.location.href = '/delayed-navigated.html'; }, 160);
  });
</script>
""",
    "/delayed-navigated.html": """<!doctype html>
<title>Delayed navigated away</title>
<main><h1>Delayed navigated away</h1></main>
""",
    "/disabled-controls.html": """<!doctype html>
<title>Disabled controls</title>
<main>
  <h1>Disabled controls</h1>
  <fieldset disabled>
    <select id="fieldsetDisabled" name="category">
      <option value="">All categories</option>
      <option value="tools">Tools</option>
      <option value="parts">Parts</option>
    </select>
  </fieldset>
  <label for="optgroupControl">Category</label>
  <select id="optgroupControl" name="category">
    <option value="">All categories</option>
    <optgroup disabled><option value="tools">Tools</option></optgroup>
    <option value="parts">Parts</option>
  </select>
</main>
""",
    "/search-scroll.html": """<!doctype html>
<title>Searchable feed</title>
<main>
  <h1>Searchable feed</h1>
  <form id="feed-search"><input id="q" name="q" type="search"><button type="submit">Search</button></form>
  <ul id="feed"><li>Initial check-in</li><li>Truck assigned</li><li>In transit</li></ul>
  <div id="feed-end" style="margin-top: 200vh">End of current batch</div>
</main>
<script>
  let started = false;
  addEventListener('scroll', () => {
    if (started || document.querySelector('#feed-end').getBoundingClientRect().bottom > innerHeight) return;
    started = true;
    setTimeout(() => {
      const item = document.createElement('li');
      item.textContent = 'Arrival scan';
      document.querySelector('#feed').append(item);
    }, 20);
  });
</script>
""",
    "/batch.json": """["Arrival scan"]""",
    "/xhr-scroll.html": """<!doctype html>
<title>XHR feed</title>
<main>
  <h1>XHR feed</h1>
  <ul id="feed"><li>Initial check-in</li><li>Truck assigned</li><li>In transit</li></ul>
  <div id="feed-end" style="margin-top: 200vh">End of current batch</div>
</main>
<script>
  let started = false;
  addEventListener('scroll', () => {
    if (started || document.querySelector('#feed-end').getBoundingClientRect().bottom > innerHeight) return;
    started = true;
    fetch('/batch.json').then((response) => response.json()).then((rows) => {
      for (const text of rows) {
        const item = document.createElement('li');
        item.textContent = text;
        document.querySelector('#feed').append(item);
      }
    }).catch(() => {});
  });
</script>
""",
    "/hostile-scroll.html": """<!doctype html>
<title>Hostile feed</title>
<main>
  <h1>Hostile feed</h1>
  <ul id="feed"><li>Initial check-in</li><li>Truck assigned</li><li>In transit</li></ul>
  <div id="feed-end" style="margin-top: 200vh">End of current batch</div>
</main>
<script>
  let started = false;
  addEventListener('scroll', () => {
    if (started || document.querySelector('#feed-end').getBoundingClientRect().bottom > innerHeight) return;
    started = true;
    fetch('/scroll-post', {method: 'POST', body: 'x'}).catch(() => {});
    setTimeout(() => { window.location.href = '/navigated.html'; }, 30);
    setTimeout(() => {
      const item = document.createElement('li');
      item.textContent = 'Hostile batch item';
      document.querySelector('#feed').append(item);
    }, 100);
  });
</script>
""",
    "/navigated.html": """<!doctype html>
<title>Navigated away</title>
<main><h1>Navigated away</h1></main>
""",
    "/pushstate-scroll.html": """<!doctype html>
<title>Pushstate feed</title>
<main>
  <h1>Pushstate feed</h1>
  <ul id="feed"><li>Initial check-in</li><li>Truck assigned</li><li>In transit</li></ul>
  <div id="feed-end" style="margin-top: 200vh">End of current batch</div>
</main>
<script>
  let started = false;
  addEventListener('scroll', () => {
    if (started || document.querySelector('#feed-end').getBoundingClientRect().bottom > innerHeight) return;
    started = true;
    setTimeout(() => history.pushState({}, '', '/pushstate-scroll.html?moved=1'), 20);
    setTimeout(() => {
      const item = document.createElement('li');
      item.textContent = 'Arrival scan';
      document.querySelector('#feed').append(item);
    }, 50);
  });
</script>
""",
    "/hash-routed.html": """<!doctype html>
<title>Hash routed</title>
<main>
  <h1>Hash routed</h1>
  <label for="hashFilter">Category</label>
  <select id="hashFilter" name="category">
    <option value="">All categories</option>
    <option value="tools">Tools</option>
    <option value="parts">Parts</option>
  </select>
</main>
""",
    "/option-labels.html": """<!doctype html>
<title>Option labels</title>
<main>
  <h1>Option labels</h1>
  <label for="labelControl">Category</label>
  <select id="labelControl" name="category">
    <option value="">All categories</option>
    <option value="books" label="Books"></option>
    <option value="parts" label="Parts">Parts fallback</option>
  </select>
  <label for="privateLabel">Team</label>
  <select id="privateLabel" name="team">
    <option value="team" label="alice@example.com">Team</option>
    <option value="other">Other</option>
  </select>
  <form id="placeholder-form" method="get" action="/search">
    <input id="pq" name="q" type="search">
    <label for="privatePlaceholder">Category</label>
    <select id="privatePlaceholder" name="category">
      <option value="" disabled selected>alice@example.com</option>
      <option value="tools">Tools</option>
    </select>
    <button type="submit">Search</button>
  </form>
</main>
""",
    "/popup-scroll.html": """<!doctype html>
<title>Popup feed</title>
<main>
  <h1>Popup feed</h1>
  <ul id="feed"><li>Initial check-in</li><li>Truck assigned</li><li>In transit</li></ul>
  <div id="feed-end" style="margin-top: 200vh">End of current batch</div>
</main>
<script>
  let started = false;
  window.popupOpened = false;
  addEventListener('scroll', () => {
    if (started || document.querySelector('#feed-end').getBoundingClientRect().bottom > innerHeight) return;
    started = true;
    const popup = window.open('/popup-target.html', '_blank');
    window.popupOpened = !!popup;
    setTimeout(() => {
      const item = document.createElement('li');
      item.textContent = 'Popup batch item';
      document.querySelector('#feed').append(item);
    }, 20);
  });
</script>
""",
    "/popup-target.html": """<!doctype html>
<title>Popup target</title>
<main><h1>Popup target</h1></main>
""",
    "/static.html": """<!doctype html>
<title>Static page</title>
<main><h1>Static page</h1><p>A short page that fits in the viewport.</p></main>
""",
}


class FixtureHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        GET_PATHS.append(self.path)
        body = PAGES.get(self.path)
        if body is None:
            self.send_error(404)
            return
        data = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        POST_PATHS.append(self.path)
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def base():
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        yield f"http://127.0.0.1:{server.server_port}"
        server.shutdown()
        thread.join()


@pytest.fixture
def browser():
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        yield browser
        browser.close()


@pytest.fixture
def page(browser):
    page = browser.new_page()
    yield page
    page.context.close()


@pytest.fixture(autouse=True)
def no_model(monkeypatch):
    def unexpected_call(*args, **kwargs):
        pytest.fail("filter/sort and scroll discovery must not call a model")

    monkeypatch.setattr(llm, "call", unexpected_call)
    monkeypatch.setattr(llm, "claude_call", unexpected_call)


def test_zero_model_select_filter_and_sort_actions(base, page):
    digest = crawl.visit(page, crawl.Recorder(page), f"{base}/filters.html")
    controls = {control["id"]: control for control in digest["select_controls"]}
    assert {"category", "sortOrder"} <= set(controls)
    assert "authToken" not in controls
    assert "paymentType" not in controls
    assert controls["category"]["options"] == [
        {"value": "", "label": "All categories"},
        {"value": "tools", "label": "Tools"},
        {"value": "parts", "label": "Parts"},
    ]

    mapped = nollm_map.site_actions({"pages": [digest]}, [], log=lambda _: None)
    category = next(action for action in mapped["actions"] if action["params"][0]["name"] == "category")
    sort = next(action for action in mapped["actions"] if action["params"][0]["name"] == "sort_order")
    assert category["kind"] == "filter"
    assert category["control_selector"] == "select#category"
    assert [option["value"] for option in category["params"][0]["options"]] == ["", "tools", "parts"]
    assert sort["kind"] == "sort"
    assert [option["value"] for option in sort["params"][0]["options"]] == ["relevance", "price-asc", "price-desc"]
    assert all("auth" not in param["name"] and "password" not in param["name"]
               for action in mapped["actions"] for param in action["params"])

    catalog = actions.catalog({"base_url": base, "templates": [], "connectors": [], "site_actions": mapped["actions"]})
    assert any(action["kind"] == "filter" and action["params"][0]["name"] == "category" for action in catalog)
    assert any(action["kind"] == "sort" and action["params"][0]["name"] == "sort_order" for action in catalog)


def test_infinite_scroll_loads_one_bounded_batch_and_stops(base, page):
    started = time.perf_counter()
    digest = crawl.visit(page, crawl.Recorder(page), f"{base}/endless.html")
    elapsed = time.perf_counter() - started
    feed = next(group for group in digest["item_groups"] if group["sample_text"] == "Initial check-in")
    assert feed["count"] == 5
    assert digest["scroll_discovery"]["attempted"] is True
    assert digest["scroll_discovery"]["changed"] is True
    assert 1 <= digest["scroll_discovery"]["steps"] <= 2
    assert 1 <= page.evaluate("window.scrollLoads") <= 2
    assert elapsed < 3.0


def test_static_non_scrollable_page_skips_scroll_wait(base, page):
    started = time.perf_counter()
    digest = crawl.visit(page, crawl.Recorder(page), f"{base}/static.html")
    elapsed = time.perf_counter() - started
    assert digest["scroll_discovery"] == {
        "attempted": False, "steps": 0, "changed": False, "reason": "not-scrollable",
    }
    assert elapsed < 1.5


def test_login_page_select_controls_are_skipped_and_not_leaked(base, page):
    digest = crawl.visit(page, crawl.Recorder(page), f"{base}/login.html")
    assert digest["select_controls"] == []
    assert "victim@example.com" not in json.dumps(digest)
    mapped = nollm_map.site_actions({"pages": [digest]}, [], log=lambda _: None)
    assert not any(action["kind"] in ("filter", "sort") for action in mapped["actions"])


def test_private_option_selects_are_rejected_before_mapping(base, page):
    digest = crawl.visit(page, crawl.Recorder(page), f"{base}/private-options.html")
    assert digest["select_controls"] == []
    leaked = json.dumps(digest)
    for secret in ("alice@example.com", "abcdef.ghijkl.mnopqr", "abcdef0123456789abcdef01", "acct_123456",
                   "sk_live_0123456789abcdef"):
        assert secret not in leaked
    mapped = nollm_map.site_actions({"pages": [digest]}, [], log=lambda _: None)
    assert not any(action["kind"] in ("filter", "sort") for action in mapped["actions"])


def test_sibling_selects_have_unique_selectors_and_exact_option_values(base, page):
    digest = crawl.visit(page, crawl.Recorder(page), f"{base}/sibling-selects.html")
    controls = digest["select_controls"]
    assert len(controls) == 2
    selectors = [control["sel"] for control in controls]
    assert len(set(selectors)) == 2
    for selector in selectors:
        assert page.locator(selector).count() == 1
    values = [option["value"] for option in controls[0]["options"]]
    assert VALUE64 in values
    assert VALUE65 not in values
    assert all(len(value) <= 64 and not value.endswith(("...", "…")) for value in values)


def _control(selector, values=("a", "b")):
    return {
        "sel": selector, "name": "category", "id": "", "aria": "", "label": "Category", "cls": "",
        "multiple": False, "options": [{"value": value, "label": value.upper()} for value in values],
    }


def _control_page(url, controls):
    return {"url": url, "status": 200, "title": "Catalog", "headings": [], "forms": [], "select_controls": controls}


def test_filter_sort_actions_deduplicate_by_selector_and_page_path_and_cap_at_16():
    first = _control_page("https://shop.test/items", [_control("select#category", ("a", "b"))])
    reordered = _control_page("https://shop.test/items", [_control("select#category", ("b", "a"))])
    other_path = _control_page("https://shop.test/other", [_control("select#category")])
    other_selector = _control_page("https://shop.test/items", [_control("select#other-category")])
    mapped = nollm_map.site_actions({"pages": [first, reordered, other_path, other_selector]}, [], log=lambda _: None)
    filters = [action for action in mapped["actions"] if action["kind"] == "filter"]
    assert len(filters) == 3
    assert {(action["control_selector"], action["page_url"]) for action in filters} == {
        ("select#category", "https://shop.test/items"),
        ("select#category", "https://shop.test/other"),
        ("select#other-category", "https://shop.test/items"),
    }

    many = [_control_page("https://shop.test/items", [_control(f"select#category-{i}")]) for i in range(20)]
    capped = nollm_map.site_actions({"pages": many}, [], log=lambda _: None)
    assert sum(action["kind"] in ("filter", "sort") for action in capped["actions"]) == 16


def test_map_context_renders_filter_and_sort_actions(monkeypatch):
    monkeypatch.setattr(scriptgen.lookup, "search", lambda *args, **kwargs: ([], 0.0))
    monkeypatch.setattr(scriptgen.lookup, "search_pages", lambda *args, **kwargs: ([], 0.0))
    site_actions = [
        {"name": "filter_category", "kind": "filter", "description": "client-side filter control 'Category'",
         "control_selector": "select#category", "input_selector": "select#category",
         "page_url": "https://shop.test/catalog",
         "params": [{"name": "category", "type": "select", "options": [
             {"value": "tools", "label": "Tools"}, {"value": "parts", "label": "Parts"},
         ]}]},
        {"name": "sort_order", "kind": "sort", "description": "client-side sort control 'Sort'",
         "control_selector": "select#sort", "input_selector": "select#sort",
         "page_url": "https://shop.test/catalog",
         "params": [{"name": "sort", "type": "select", "options": [
             {"value": "relevance", "label": "Relevance"}, {"value": "price-asc", "label": "Price: low to high"},
         ]}]},
    ]
    m = {"site": "shop.test", "base_url": "https://shop.test/", "templates": [], "connectors": [],
         "site_actions": site_actions, "pages": []}
    text = scriptgen.map_context(m, "filter tools", "https://shop.test/")
    assert "filter_category (filter)" in text
    assert "select 'select#category' on https://shop.test/catalog" in text
    assert "'tools'='Tools'" in text
    assert "sort_order (sort)" in text
    assert "select 'select#sort' on https://shop.test/catalog" in text
    assert "'price-asc'='Price: low to high'" in text
    assert "url None" not in text


def test_visible_risky_button_text_inside_form_excludes_select(base, page):
    digest = crawl.visit(page, crawl.Recorder(page), f"{base}/risky-buttons.html")
    controls = {control["id"]: control for control in digest["select_controls"]}
    assert "controlSafe" in controls
    for control_id in ("control1", "control2", "control3", "control4", "control5", "controlRolePurchase"):
        assert control_id not in controls


def test_login_urls_and_bot_challenge_pages_never_publish_select_controls(base, page):
    digest = crawl.visit(page, crawl.Recorder(page), f"{base}/login")
    assert digest["title"] == "Welcome"
    assert digest["select_controls"] == []

    digest = crawl.visit(page, crawl.Recorder(page), f"{base}/bot-challenge.html")
    assert digest["select_controls"] == []

    for path in ("/login", "/signin", "/auth"):
        assert crawl._select_controls_blocked({"url": f"https://shop.test{path}", "title": "Welcome"}, 200)
        pg = _control_page(f"https://shop.test{path}", [_control("select#category")])
        mapped = nollm_map.site_actions({"pages": [pg]}, [], log=lambda _: None)
        assert not any(action["kind"] in ("filter", "sort") for action in mapped["actions"])

    challenge = _control_page("https://shop.test/catalog", [_control("select#category")])
    challenge["title"] = "Just a moment"
    mapped = nollm_map.site_actions({"pages": [challenge]}, [], log=lambda _: None)
    assert not any(action["kind"] in ("filter", "sort") for action in mapped["actions"])


def test_hash_login_routes_suppress_select_controls(base, page):
    digest = crawl.visit(page, crawl.Recorder(page), f"{base}/hash-routed.html#/signin")
    assert digest["select_controls"] == []
    assert crawl._select_controls_blocked({"url": "https://shop.test/#/signin", "title": "Welcome"}, 200)
    pg = _control_page("https://shop.test/#/signin", [_control("select#category")])
    mapped = nollm_map.site_actions({"pages": [pg]}, [], log=lambda _: None)
    assert not any(action["kind"] in ("filter", "sort") for action in mapped["actions"])


def test_option_labels_are_captured_and_included_in_privacy_checks(base, page):
    digest = crawl.visit(page, crawl.Recorder(page), f"{base}/option-labels.html")
    controls = {control["id"]: control for control in digest["select_controls"]}
    assert controls["labelControl"]["options"][:3] == [
        {"value": "", "label": "All categories"},
        {"value": "books", "label": "Books"},
        {"value": "parts", "label": "Parts"},
    ]
    assert "privateLabel" not in controls

    placeholder_input = next(
        input_ for form in digest["forms"] for input_ in form["inputs"] if input_["id"] == "privatePlaceholder"
    )
    assert placeholder_input["widget"]["kind"] == "select"
    assert "placeholder" not in placeholder_input["widget"]
    assert "alice@example.com" not in json.dumps(digest)


def test_embedded_email_and_token_option_text_is_rejected_before_capture(base, page):
    digest = crawl.visit(page, crawl.Recorder(page), f"{base}/embedded-private-options.html")
    assert digest["select_controls"] == []
    leaked = json.dumps(digest)
    for secret in ("team@example.test", "abcdef.ghijkl.mnopqr", "sk_live_0123456789abcdef",
                   "abcdef0123456789abcdef01"):
        assert secret not in leaked
    for option in (
        {"value": "blue", "label": "Blue (team@example.test)"},
        {"value": "prefix abcdef.ghijkl.mnopqr suffix", "label": "Tokenized"},
        {"value": "prefix sk_live_0123456789abcdef suffix", "label": "Secret bearing"},
        {"value": "prefix abcdef0123456789abcdef01 suffix", "label": "Opaque token"},
    ):
        assert nollm_map._private_option(option)


def test_unrelated_static_group_does_not_hide_structural_scroll_growth(base, page):
    digest = crawl.visit(page, crawl.Recorder(page), f"{base}/static-group-scroll.html")
    feed = next(group for group in digest["item_groups"] if group["sample_text"] == "First row")
    assert feed["count"] == 3
    assert digest["scroll_discovery"]["changed"] is True
    assert digest["scroll_discovery"]["new_items"] == 1


def test_scroll_guard_remains_active_for_delayed_posts_and_navigation(base, page):
    GET_PATHS.clear()
    POST_PATHS.clear()
    url = f"{base}/delayed-hostile-scroll.html"
    digest = crawl.visit(page, crawl.Recorder(page), url)
    assert digest["scroll_discovery"]["changed"] is True
    page.wait_for_timeout(300)
    assert page.url != f"{base}/delayed-navigated.html"
    assert POST_PATHS == []
    assert "/delayed-navigated.html" not in GET_PATHS
    aborted = digest["scroll_discovery"].get("aborted_requests", [])
    assert any(request["method"] == "POST" and request["url"].endswith("/delayed-post") for request in aborted)
    assert any(request["navigation"] and request["url"].endswith("/delayed-navigated.html") for request in aborted)


def test_scroll_guard_aborts_and_closes_popups(base, page):
    GET_PATHS.clear()
    digest = crawl.visit(page, crawl.Recorder(page), f"{base}/popup-scroll.html")
    assert digest["scroll_discovery"]["changed"] is True
    assert page.evaluate("window.popupOpened") is True
    assert len(page.context.pages) == 1
    assert "/popup-target.html" not in GET_PATHS
    aborted = digest["scroll_discovery"].get("aborted_requests", [])
    assert any(request["navigation"] and request["url"].endswith("/popup-target.html") for request in aborted)


def test_crawl_browser_context_blocks_service_workers():
    assert crawl._browser_context_kwargs()["service_workers"] == "block"


def test_effective_disabled_state_includes_fieldset_and_optgroup(base, page):
    digest = crawl.visit(page, crawl.Recorder(page), f"{base}/disabled-controls.html")
    controls = {control["id"]: control for control in digest["select_controls"]}
    assert "fieldsetDisabled" not in controls
    assert "optgroupControl" in controls
    values = [option["value"] for option in controls["optgroupControl"]["options"]]
    assert values == ["", "parts"]


def test_map_context_preserves_exact_executable_option_values(monkeypatch):
    monkeypatch.setattr(scriptgen.lookup, "search", lambda *args, **kwargs: ([], 0.0))
    monkeypatch.setattr(scriptgen.lookup, "search_pages", lambda *args, **kwargs: ([], 0.0))
    exact_value = "  keep  multiple   spaces plus a very very very long executable value  "
    normalized = " ".join(exact_value.split())
    action = {"name": "filter_category", "kind": "filter", "description": "client-side filter control 'Category'",
              "control_selector": "select#category", "input_selector": "select#category",
              "page_url": "https://shop.test/catalog",
              "params": [{"name": "category", "type": "select", "options": [
                  {"value": exact_value, "label": "A human readable label that is also quite long"},
                  {"value": "tools", "label": "Tools"},
              ]}]}
    m = {"site": "shop.test", "base_url": "https://shop.test/", "templates": [], "connectors": [],
         "site_actions": [action], "pages": []}
    text = scriptgen.map_context(m, "filter tools", "https://shop.test/")
    assert repr(exact_value) in text
    assert repr(normalized) not in text
    assert exact_value[:31] + "…" not in text


def test_probe_forms_still_work_after_scroll_guarded_mapping_page(base, page):
    digest = crawl.visit(page, crawl.Recorder(page), f"{base}/search-scroll.html")
    assert digest["scroll_discovery"]["changed"] is True
    probes = crawl.probe_forms(page, crawl.Recorder(page), digest, ["wrench"])
    assert len(probes) == 1
    assert "error" not in probes[0]
    assert probes[0]["landed_url"].startswith(f"{base}/search-scroll.html")


def test_zero_scroll_wait_skips_wait_for_function_and_wait_is_clamped(base, page, monkeypatch):
    monkeypatch.setattr(crawl, "SCROLL_WAIT_MS", 0)
    calls = []
    original = type(page).wait_for_function

    def tracking_wait(self, *args, **kwargs):
        calls.append(kwargs)
        if kwargs.get("timeout", 0) <= 0:
            raise AssertionError("ATLAS_SCROLL_WAIT_MS=0 must not reach Playwright as timeout=0")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(type(page), "wait_for_function", tracking_wait)
    started = time.perf_counter()
    digest = crawl.visit(page, crawl.Recorder(page), f"{base}/endless.html")
    elapsed = time.perf_counter() - started
    assert calls == []
    assert digest["scroll_discovery"]["wait_ms"] == 0
    assert elapsed < 1.5
    assert crawl._bounded_scroll_wait_ms(99999) == 5000
    assert crawl._bounded_scroll_wait_ms("not-a-number") == 500


def test_spinner_does_not_win_the_race_against_the_next_batch(base, page):
    digest = crawl.visit(page, crawl.Recorder(page), f"{base}/spinner-scroll.html")
    feed = next(group for group in digest["item_groups"] if group["sample_text"] == "Initial check-in")
    assert feed["count"] == 4
    assert digest["scroll_discovery"]["changed"] is True
    assert digest["scroll_discovery"]["new_items"] == 1


def test_scroll_probe_still_allows_read_only_get_batches(base, page):
    GET_PATHS.clear()
    digest = crawl.visit(page, crawl.Recorder(page), f"{base}/xhr-scroll.html")
    feed = next(group for group in digest["item_groups"] if group["sample_text"] == "Initial check-in")
    assert feed["count"] == 4
    assert "/batch.json" in GET_PATHS
    assert digest["scroll_discovery"]["changed"] is True


def test_scroll_probe_aborts_posts_and_document_navigation(base, page):
    GET_PATHS.clear()
    POST_PATHS.clear()
    url = f"{base}/hostile-scroll.html"
    digest = crawl.visit(page, crawl.Recorder(page), url)
    meta = digest["scroll_discovery"]
    assert page.url != f"{base}/navigated.html"
    assert digest["url"] == url
    assert meta["reason"] == "url-changed"
    assert meta["changed"] is False
    assert POST_PATHS == []
    assert "/navigated.html" not in GET_PATHS
    aborted = meta.get("aborted_requests", [])
    assert any(request["method"] == "POST" and request["url"].endswith("/scroll-post") for request in aborted)
    assert any(request["navigation"] and request["url"].endswith("/navigated.html") for request in aborted)


def test_same_document_url_change_is_not_redigested_under_the_old_url(base, page):
    url = f"{base}/pushstate-scroll.html"
    digest = crawl.visit(page, crawl.Recorder(page), url)
    meta = digest["scroll_discovery"]
    assert page.url == f"{url}?moved=1"
    assert meta["changed"] is False
    assert meta["reason"] == "url-changed"
    assert digest["url"] == url
    feed = next(group for group in digest["item_groups"] if group["sample_text"] == "Initial check-in")
    assert feed["count"] == 3


def test_non_scrollable_fast_path_does_not_count_descendants_or_read_text():
    class FastPathPage:
        url = "https://shop.test/"

        def evaluate(self, script, arg=None):
            if script == crawl.SCROLLABLE_CHECK_JS:
                return False
            if script == crawl.SCROLL_STATE_JS:
                raise AssertionError("non-scrollable fast path counted DOM nodes or read innerText")
            raise AssertionError("unexpected scroll-probe evaluation")

    resp = SimpleNamespace(status=200, request=SimpleNamespace(method="GET"))
    changed, meta = crawl._scroll_discovery(
        FastPathPage(), {"title": "Static", "item_groups": [{"item_sel": "ul > li"}]}, resp, "https://shop.test/",
    )
    assert changed is False
    assert meta["reason"] == "not-scrollable"
