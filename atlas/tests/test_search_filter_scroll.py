"""Zero-model discovery of client-side select filters/sorts and bounded infinite-scroll batches."""
import http.server
import threading
import time

import pytest
from playwright.sync_api import sync_playwright

from atlas import actions, crawl, llm, nollm_map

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
  <label for="password">Password</label>
  <input id="password" type="password">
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
    "/static.html": """<!doctype html>
<title>Static page</title>
<main><h1>Static page</h1><p>A short page that fits in the viewport.</p></main>
""",
}


class FixtureHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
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
