"""Offline checks of Atlas stages, not of model task understanding."""
import functools
import http.server
import re
import threading
import time
from pathlib import Path
from textwrap import dedent, indent
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import sync_playwright

from atlas import actions, compiled, crawl, llm, look, mapper, nollm_map, rt, scriptgen

FIXTURES = Path(__file__).parent / "fixtures" / "probes"
PICKUP_ANSWER = "Collect at counter seven"


class ProbeFailure(AssertionError):
    """Only the capability under test, not a broken fixture or setup."""


class FixtureHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def base():
    handler = functools.partial(FixtureHandler, directory=str(FIXTURES))
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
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
        pytest.fail("Offline probes must not call a model")

    monkeypatch.setattr(llm, "call", unexpected_call)
    monkeypatch.setattr(llm, "claude_call", unexpected_call)
    monkeypatch.delenv("ATLAS_STORAGE_STATE", raising=False)


def run_fixture_script(browser, url, body):
    code = f"def run(page):\n    goto(page, {url!r})\n" + indent(dedent(body).strip(), "    ")
    scriptgen.guard(code)
    scope = {"goto": rt.goto}
    exec(code, scope)
    result = rt.run_in_browser(browser, scope["run"])
    assert result["error"] is None, result
    return result


def walk(page, base, path, action, monkeypatch, budget=5):
    url = f"{base}/{path}"
    task = {"task": "Find the pickup details", "start_url": url}
    navigator = look.Navigator(task, urlsplit(base).netloc, None, lambda *args: None)
    target = f"{base}/overlays.html?details=1"

    def choose(observation, deadline, instruction):
        if not navigator.steps:
            assert target in {link["href"] for link in observation.links}
            return {"action": action, "target": target}
        return {"action": "done", "target": ""}

    monkeypatch.setattr(navigator, "_call", choose)
    navigator._walk(page, url, url, "probe", time.monotonic() + budget, [])
    return navigator


def test_pagination_crawl_discovers_second_page(base):
    url = f"{base}/pagination.html"
    result = crawl.crawl(urlsplit(base).netloc, {
        "seeds": [url], "allow": re.escape(url), "deny": r"(?!)",
        "max_pages": 4, "per_shape": 4, "delay_s": 0,
    }, log=lambda _: None)
    assert result["errors"] == []
    assert f"{url}?page=2" in {d["url"] for d in result["pages"]}


def test_pagination_runtime_finds_second_page_link(base, page):
    url = f"{base}/pagination.html"
    rt.goto(page, url)
    assert rt.follow(page, "#inventory a", "Cobalt wrench", next_sel=".next-page") == f"{url}?page=3"
    assert rt.page_title(page) == "Cobalt wrench details"


@pytest.mark.xfail(strict=True, raises=ProbeFailure, reason=(
    "compiled.py:148-156,344-353 cannot derive a unique selector for an unadorned table cell in narrow mode"
))
def test_data_table_static_cell_compiles_and_replays(base, page):
    url = f"{base}/table.html"
    rt.goto(page, url)
    selector = "#stock-table tbody tr:first-child td:nth-child(2)"
    answer = rt.read_field(page, selector)
    assert answer == "A-17"
    code = f"def run(page):\n    goto(page, {url!r})\n    return read_field(page, {selector!r})"
    entry, reason = compiled.build(code, url, answer, wide=False)
    if entry is None and reason == "no element whose whole text is the answer, with a unique selector":
        raise ProbeFailure(reason)
    assert entry, reason
    result = compiled.replay(entry)
    assert result["error"] is None
    assert result["answer"] == "A-17"


def test_data_table_digest_exposes_column_candidates(base, page):
    digest = crawl.visit(page, crawl.Recorder(page), f"{base}/table.html")
    rows = next(group for group in digest["item_groups"] if group["item_sel"].endswith(" > tr"))
    assert rows["count"] == 3
    assert [field["text"] for field in rows["fields"]] == ["Gasket", "A-17", "8"]
    fields = [{"name": name, "rel": field["rel"], "attr": "text"}
              for name, field in zip(("part", "aisle", "count"), rows["fields"])]
    assert rt.read_list(page, rows["item_sel"], fields) == [
        {"part": "Gasket", "aisle": "A-17", "count": "8"},
        {"part": "Washer", "aisle": "C-12", "count": "24"},
        {"part": "Bracket", "aisle": "B-03", "count": ""},
    ]


def test_native_select_and_date_submit_from_mapped_fields(base, page):
    digest = crawl.visit(page, crawl.Recorder(page), f"{base}/form.html")
    form, = mapper.template_forms(digest)
    assert form["fields"]["Office"]["options"] == ["North desk", "West desk"]
    assert form["fields"]["Arrival date"]["type"] == "date"
    rt.fill_form(page, form["fields"], {"Office": "West desk", "Arrival date": "2030-03-05"}, form["submit"])
    assert rt.read_field(page, "#availability") == "Two slots available"


def test_download_link_is_discovered_and_guarded_script_downloads(base, page, browser):
    url = f"{base}/download.html"
    digest = crawl.visit(page, crawl.Recorder(page), url)
    assert f"{base}/stock.csv" in {href for group in digest["link_groups"] for href in group["hrefs"]}
    result = run_fixture_script(browser, url, """
        with page.expect_download() as event:
            page.get_by_role("link", name="Download CSV").click()
        download = event.value
        if download.failure() is not None:
            raise RuntimeError(download.failure())
        return download.suggested_filename
    """)
    assert result["answer"] == "warehouse-stock.csv"


@pytest.mark.xfail(strict=True, raises=ProbeFailure, reason=(
    "rt.py:364-373 captures top-level page text only, so scriptgen.py:272-273 cannot ground iframe answers"
))
def test_iframe_answer_is_grounded_after_guarded_script_reads_it(base, browser):
    result = run_fixture_script(browser, f"{base}/iframe.html", """
        return page.frame_locator("iframe").locator("#carrier-status").inner_text()
    """)
    assert result["answer"] == "Delivered to the north depot"
    error = scriptgen.grounding(result, urlsplit(base).netloc)
    if error:
        raise ProbeFailure(error)


@pytest.mark.xfail(strict=True, raises=ProbeFailure, reason=(
    "crawl.py:97-104 digests after navigation/network settle, but does not scroll to discover more rows"
))
def test_infinite_scroll_digest_includes_next_batch(base, page):
    digest = crawl.visit(page, crawl.Recorder(page), f"{base}/infinite-scroll.html")
    feed = next(group for group in digest["item_groups"] if group["sample_text"] == "Initial check-in")
    page.locator("#feed-end").scroll_into_view_if_needed()
    page.get_by_text("Arrival scan", exact=True).wait_for()
    if feed["count"] != 4:
        raise ProbeFailure(f"Digest counted {feed['count']}; scrolling reveals the fourth entry")


def test_look_dismisses_cookie_banner_and_reaches_details(base, page, monkeypatch):
    navigator = walk(page, base, "overlays.html?cookie=1", "click", monkeypatch)
    assert navigator.first.consent_dismissed
    assert navigator.steps[0]["ok"]
    assert PICKUP_ANSWER in navigator.last.text


@pytest.mark.xfail(strict=True, raises=ProbeFailure, reason=(
    "look.py:227-239,426-428 dismisses only consent; :496-517 cannot close a blocking non-link modal"
))
def test_look_reaches_details_behind_welcome_modal(base, page, monkeypatch):
    navigator = walk(page, base, "overlays.html?modal=1", "click", monkeypatch, budget=2)
    if not navigator.steps[0].get("ok"):
        assert page.get_by_role("dialog", name="Welcome").is_visible()
        raise ProbeFailure(navigator.failed_targets)
    assert PICKUP_ANSWER in navigator.last.text


def test_look_can_goto_url_from_new_tab_link(base, page, monkeypatch):
    navigator = walk(page, base, "new-tab.html", "goto", monkeypatch)
    assert navigator.steps[0]["ok"]
    assert PICKUP_ANSWER in navigator.last.text


def test_look_click_reaches_destination_of_new_tab_link(base, page, monkeypatch):
    navigator = walk(page, base, "new-tab.html", "click", monkeypatch)
    assert navigator.steps[0]["ok"], navigator.failed_targets
    assert navigator.last.url == f"{base}/overlays.html?details=1"
    assert PICKUP_ANSWER in navigator.last.text
    assert page.context.pages == [page]


def test_guarded_script_searches_then_filters_client_results(base, browser):
    result = run_fixture_script(browser, f"{base}/search-filter.html", """
        page.get_by_role("searchbox").fill("adapter")
        page.get_by_role("button", name="Search").click()
        page.get_by_label("Category").select_option(label="Plumbing")
        return page.locator("#search-results li").inner_text()
    """)
    assert result["answer"] == "Plumbing adapter"
    assert scriptgen.grounding(result, urlsplit(base).netloc) is None


@pytest.mark.xfail(strict=True, raises=ProbeFailure, reason=(
    "nollm_map.py:109-117,119-141 emits a search action but no action for the standalone client-side filter"
))
def test_zero_model_catalog_exposes_search_and_category_filter(base, page):
    digest = crawl.visit(page, crawl.Recorder(page), f"{base}/search-filter.html")
    mapped = nollm_map.site_actions({"pages": [digest]}, [], log=lambda _: None)
    catalog = actions.catalog({"base_url": base, "templates": [], "connectors": [], "site_actions": mapped["actions"]})
    assert any(action["kind"] == "form" and action["params"][0]["name"] == "q" for action in catalog)
    if not any(param["name"] == "category" for action in catalog for param in action["params"]):
        raise ProbeFailure(catalog)
