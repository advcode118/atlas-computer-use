"""Behaviour tests for the code pilot's page-reading and browser-submit guard."""
import http.server
import threading
import time
from types import SimpleNamespace

import pytest

from atlas.compass.pageweb import NeedsApproval, Page, PageError, Web


def html_page(body: str) -> Page:
    return Page("https://example.test/asked", "https://example.test/final", 200, "text/html", body)


class FormHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, status: int, body: str) -> None:
        raw = body.encode()
        self.send_response(status)
        self.send_header("content-type", "text/html; charset=utf-8")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path == "/counted":
            self._send(200, "<html><body><button id=show onclick=\"fetch('/g/collect',{method:'POST',body:'x'});"
                            "document.body.append('shown')\">Show</button></body></html>")
        elif self.path == "/late":
            self._send(200, "<html><body><script>setTimeout(()=>document.body.append('arrived at last'),900)</script></body></html>")
        elif self.path == "/selfsend":
            self._send(200, "<html><body><p>" + "text " * 60 + "</p><script>setTimeout(()=>fetch('/obscure',{method:'POST'}),2000)"
                            "</script></body></html>")
        elif self.path == "/flicker":  # the words show, go away while the page settles, and come back with the rest
            self._send(200, "<html><body><div id=ready style='display:none'>x</div><div id=nosize></div><main><table><tr><td>cell</td></tr></table></main>"
                            "<p id=s></p><script>const s=document.getElementById('s'); s.textContent='score 3';"
                            "setTimeout(()=>s.textContent='',150); setTimeout(()=>s.textContent='score 3 final',2500)</script>"
                            "<p>" + "text " * 60 + "</p></body></html>")
        elif self.path == "/sensor":
            self._send(200, "<html><body><button id=show onclick=\"setTimeout(()=>fetch('/obscure',{method:'POST'}),1000)\">Show"
                            "</button><p>" + "text " * 60 + "</p></body></html>")
        elif self.path == "/form":
            self._send(200, """
                <html><body>
                <p>search and account form fixture text search and account form fixture text search and account form fixture text search and account form fixture text search and account form fixture text search and account form fixture text search and account form fixture text search and account form fixture text search and account form fixture text search and account form fixture text search and account form fixture text search and account form fixture text search and account form fixture text search and account form fixture text search and account form fixture text search and account form fixture text </p>
                <form action="/commit" method="post">
                  <input id="name" name="name"><button id="save" type="submit">Save</button>
                </form>
                <form action="/search" method="post">
                  <input id="q" name="q"><button id="find" type="submit">Find</button>
                </form>
                </body></html>
            """)
        else:
            self._send(404, "not here")

    def do_POST(self):
        length = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(length).decode(errors="replace")
        with self.server.lock:
            self.server.posts.append((self.path, body))
        if self.path == "/search":
            self._send(200, "<html><body><h1>Results for the query</h1></body></html>")
        elif self.path == "/commit":
            self._send(200, "<html><body>committed</body></html>")
        else:
            self._send(404, "not here")


@pytest.fixture
def form_server():
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), FormHandler) as server:
        server.lock = threading.Lock()
        server.posts = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        yield SimpleNamespace(url=f"http://127.0.0.1:{server.server_port}", server=server)
        server.shutdown()
        thread.join()


def test_table_fills_rowspans_and_colspans_without_repeating_headers():
    page = html_page("""
        <table>
          <tr><th>Name</th><th>Q1</th><th>Q2</th></tr>
          <tr><th rowspan="2">Alpha</th><td colspan="2">both quarters</td></tr>
          <tr><td>east</td><td>west</td></tr>
        </table>
    """)
    table = page.tables[0]
    assert table.grid == [
        ["Name", "Q1", "Q2"],
        ["Alpha", "both quarters", "both quarters"],
        ["Alpha", "east", "west"],
    ]
    assert table.header == ["Name", "Q1", "Q2"]
    assert table.rows == [["Alpha", "both quarters", "both quarters"], ["Alpha", "east", "west"]]
    assert table.dicts()[1] == {"Name": "Alpha", "Q1": "east", "Q2": "west"}


def test_two_header_rows_keep_column_names_and_leave_data_rows_in_place():
    """Two header rows, and what ``Table.header`` does with each.

    In ``thead``, a title repeated across the first row is not a column name. The next row's
    cells are the column names; they used to be dropped while that title was the whole header.
    A group label and the per-column label under it are both part of the column name, so they
    are joined. In both tables the body row stays the only data row.

    A second header row that repeats one label across the table is not part of each column
    name, so the header stays the first row.

    Outside ``thead`` the header is only the first row. The second all-``th`` row is not folded
    into the header and is not a data row; its cells remain on ``grid`` only.
    """
    season = html_page("""
        <table>
          <thead>
            <tr><th colspan="3">2005 Atlantic hurricane season</th></tr>
            <tr><th>Name</th><th>Damage</th><th>Deaths</th></tr>
          </thead>
          <tbody><tr><td>Katrina</td><td>$125 billion</td><td>1,392</td></tr></tbody>
        </table>
    """)
    table = season.tables[0]
    assert table.grid[0] == ["2005 Atlantic hurricane season"] * 3
    assert table.header == ["Name", "Damage", "Deaths"]
    assert table.rows == [["Katrina", "$125 billion", "1,392"]]
    assert table.dicts() == [{"Name": "Katrina", "Damage": "$125 billion", "Deaths": "1,392"}]

    grouped = html_page("""
        <table>
          <thead>
            <tr><th rowspan="2">Item</th><th colspan="2">Sales</th></tr>
            <tr><th>Domestic</th><th>Export</th></tr>
          </thead>
          <tbody><tr><td>Widgets</td><td>10</td><td>4</td></tr></tbody>
        </table>
    """)
    table = grouped.tables[0]
    assert table.header == ["Item", "Sales Domestic", "Sales Export"]
    assert table.rows == [["Widgets", "10", "4"]]
    assert table.dicts() == [{"Item": "Widgets", "Sales Domestic": "10", "Sales Export": "4"}]

    titled = html_page("""
        <table>
          <thead>
            <tr><th>Name</th><th>Damage</th><th>Deaths</th></tr>
            <tr><th colspan="3">notes</th></tr>
          </thead>
          <tbody><tr><td>Katrina</td><td>125</td><td>1392</td></tr></tbody>
        </table>
    """)
    table = titled.tables[0]
    assert table.header == ["Name", "Damage", "Deaths"]
    assert table.rows == [["Katrina", "125", "1392"]]

    plain = html_page("""
        <table>
          <tr><th>Name</th><th>Damage</th><th>Deaths</th></tr>
          <tr><th>text</th><th>usd</th><th>count</th></tr>
          <tr><td>Katrina</td><td>125</td><td>1392</td></tr>
        </table>
    """)
    table = plain.tables[0]
    assert table.header == ["Name", "Damage", "Deaths"]
    assert table.rows == [["Katrina", "125", "1392"]]
    assert table.grid[1] == ["text", "usd", "count"]


def test_nested_tables_keep_their_own_rows():
    page = html_page(
        '<table><tr><td>outer before'
        '<table><caption>inner cap</caption><tr><td>inner</td></tr></table>'
        'outer after</td></tr></table>'
    )
    assert len(page.tables) == 2
    outer, inner = page.tables
    assert outer.grid == [["outer before inner cap inner outer after"]]
    assert inner.caption == "inner cap"
    assert inner.grid == [["inner"]]


def test_nested_table_caption_is_not_attributed_to_the_outer_table():
    page = html_page("""
        <table><tr><td>outer<table><caption>inner cap</caption><tr><td>inner</td></tr></table></td></tr></table>
    """)
    outer, _inner = page.tables
    assert outer.caption == ""


def test_page_text_skips_script_and_hidden_content_and_joins_table_cells():
    page = html_page("""
        <html><body>
          <script>secret script words</script>
          <style>.x { color: red }</style>
          <p>visible intro</p>
          <div hidden>hidden words</div>
          <div style="display: none">also hidden</div>
          <table><tr><td>left</td><td>right</td></tr><tr><td>bottom left</td><td>bottom right</td></tr></table>
        </body></html>
    """)
    assert page.text == "visible intro\nleft | right\nbottom left | bottom right"


def test_links_resolve_against_base_href():
    page = html_page("""
        <html><head><base href="https://cdn.example.test/root/"></head><body>
          <a href="next/page.html">Next page</a>
          <a href="/absolute">Absolute</a>
          <a href="javascript:alert(1)">not followed</a>
        </body></html>
    """)
    assert page.links == [
        ("Next page", "https://cdn.example.test/root/next/page.html"),
        ("Absolute", "https://cdn.example.test/absolute"),
    ]


def test_csv_ignores_a_utf8_bom():
    page = Page("https://example.test/data.csv", "https://example.test/data.csv", 200,
                "text/csv", "\ufeffname,amount\nAda,42\n")
    assert page.csv() == [{"name": "Ada", "amount": "42"}]
    assert page.csv_rows() == [["name", "amount"], ["Ada", "42"]]


def test_thin_script_built_page_uses_the_browser_path(monkeypatch):
    url = "https://thin.test/"
    calls = {"plain": [], "rendered": []}

    def plain(self, asked):
        calls["plain"].append(asked)
        return Page(asked, asked, 200, "text/html",
                    "<html><body><script>document.body.textContent = 'built'</script></body></html>")

    def rendered(self, asked, wait_for=""):
        calls["rendered"].append(asked)
        return Page(asked, asked, 200, "text/html", "<html><body>built</body></html>", rendered=True)

    monkeypatch.setattr(Web, "_plain", plain)
    monkeypatch.setattr(Web, "_rendered", rendered)
    page = Web("open thin.test").get(url)
    assert calls == {"plain": [url], "rendered": [url]}
    assert page.rendered is True
    assert page.text == "built"


def test_private_addresses_are_refused_unless_the_goal_names_the_host(form_server):
    url = form_server.url + "/form"
    with pytest.raises(PageError, match="not a public address"):
        Web("read a public page").get(url)

    page = Web(f"open {url} and read the form").get(url)
    assert page.status == 200
    assert "Save" in page.text


def test_shared_cache_opens_one_address_once_when_many_threads_ask(monkeypatch):
    url = "https://cache.test/data"
    calls = []
    calls_lock = threading.Lock()
    workers = 8

    class SlowCache(dict):
        """Widen the gap between looking a page up and storing it."""
        def get(self, key, default=None):
            value = super().get(key, default)
            time.sleep(0.02)
            return value

    def plain(self, asked):
        with calls_lock:
            calls.append(asked)
        time.sleep(0.05)
        return Page(asked, asked, 200, "text/html", "<html><body><p>" + "data " * 200 + "</p></body></html>")

    monkeypatch.setattr(Web, "_plain", plain)
    cache = SlowCache()
    webs = [Web(f"open {url}", cache=cache) for _ in range(workers)]
    pages = [None] * workers

    def ask(i, web):
        pages[i] = web.get(url)

    threads = [threading.Thread(target=ask, args=(i, web)) for i, web in enumerate(webs)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
    assert not any(thread.is_alive() for thread in threads)

    assert len({id(page) for page in pages}) == 1
    assert calls == [url]


def test_browser_session_blocks_non_search_post_but_allows_a_search_post(form_server):
    web = Web(f"open {form_server.url}/form and use its search")
    session = web.browser(form_server.url + "/form")
    try:
        session.fill("#name", "Alice")
        with pytest.raises(NeedsApproval, match="needs the user's approval"):
            session.click("#save")
        with form_server.server.lock:
            assert not any(path == "/commit" for path, _body in form_server.server.posts)

        session.go(form_server.url + "/form")
        session.fill("#q", "Alice")
        session.click("#find")
        page = session.page()
        assert "Results for the query" in page.text
        with form_server.server.lock:
            assert any(path == "/search" and "q=Alice" in body for path, body in form_server.server.posts)
    finally:
        session.close()
        web.close()


def test_a_visitor_counter_is_dropped_without_stopping_the_step(form_server):
    web = Web(f"open {form_server.url}/counted")
    session = web.browser(form_server.url + "/counted")
    try:
        assert "shown" in session.click("#show").page().text
        assert not web.blocked
        with form_server.server.lock:
            assert form_server.server.posts == []
    finally:
        session.close()
        web.close()


def test_waiting_for_words_returns_the_page_once_they_show(form_server):
    web = Web(f"open {form_server.url}/late")
    page = web.get(form_server.url + "/late", wait_for="arrived at last")
    assert page.rendered and "arrived at last" in page.text
    with pytest.raises(PageError, match="did not show up"):
        session = web.browser(form_server.url + "/late")
        session.wait_for("never here", 300)
    web.close()


def test_wait_for_takes_any_selector_but_only_a_visible_match(form_server):
    web = Web(f"open {form_server.url}/flicker")
    assert web.get(form_server.url + "/flicker", wait_for="main table").rendered
    session = web.browser(form_server.url + "/flicker")
    with pytest.raises(PageError, match="did not show up"):
        session.wait_for("#ready", 300)
    web.close()


def test_words_that_vanish_again_are_waited_for_until_they_stay(form_server):
    web = Web(f"open {form_server.url}/flicker")
    page = web.get(form_server.url + "/flicker", wait_for="score 3")
    assert "score 3" in page.text and "final" in page.text
    web.close()


def test_a_page_sending_something_by_itself_is_refused_but_does_not_stop_a_wait(form_server):
    web = Web(f"open {form_server.url}/selfsend")
    session = web.browser(form_server.url + "/selfsend")
    try:
        session.wait(2500)
        assert any("/obscure" in b for b in web.blocked)
        with form_server.server.lock:
            assert form_server.server.posts == []
    finally:
        session.close()
        web.close()


def test_a_refused_send_that_comes_late_after_a_click_is_reported_by_the_next_step(form_server):
    web = Web(f"open {form_server.url}/sensor")
    session = web.browser(form_server.url + "/sensor")
    try:
        session.click("#show")
        with pytest.raises(NeedsApproval, match="/obscure"):
            session.wait(1500)
        with form_server.server.lock:
            assert form_server.server.posts == []
    finally:
        session.close()
        web.close()


def test_a_session_tells_a_missing_page_from_a_real_one(form_server):
    web = Web(f"open {form_server.url}/form")
    session = web.browser(form_server.url + "/form")
    assert session.page().status == 200
    missing = session.go(form_server.url + "/nowhere").page()
    assert (missing.status, missing.asked) == (404, form_server.url + "/nowhere")
    assert session.go(form_server.url + "/form").page().status == 200
    web.close()


def test_a_refused_send_in_one_tab_does_not_stop_another(form_server):
    web = Web(f"open {form_server.url}/selfsend and {form_server.url}/form")
    sender, searcher = web.browser(form_server.url + "/selfsend"), web.browser(form_server.url + "/form")
    sender.wait(2500)
    assert web.blocked
    assert "Results for the query" in searcher.fill("#q", "Alice").click("#find").page().text
    web.close()


def test_an_element_without_size_is_not_shown(form_server):
    web = Web(f"open {form_server.url}/flicker")
    session = web.browser(form_server.url + "/flicker")
    with pytest.raises(PageError, match="did not show up"):
        session.wait_for("#nosize", 300)
    web.close()
