"""Adversarial loopback contract for Compass's rendered table lookup.

Every page is invented for this file, served by the stdlib HTTP server below, and read
through the public ``read_table`` entry point. There are no mocks and no held-out rows.
"""
from __future__ import annotations

import http.server
import threading
from urllib.parse import urlsplit

import pytest

from atlas.compass.table_evidence import TableHit

pytestmark = pytest.mark.usefixtures("rejected_table_candidate")

HEADERS = ("Name", "Price")
ROWS = (("Alice Smith", "$12"), ("Bob", "$9"))


class FixtureHTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True


class FixtureHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.site.handle(self)


class LocalSite:
    def __init__(self):
        self.routes = {}
        self.request_paths = []
        self.lock = threading.Lock()
        self.base_url = ""

    def url(self, path: str) -> str:
        return self.base_url + path

    def add_route(self, path: str, responder):
        assert path.startswith("/")
        with self.lock:
            self.routes[path] = responder

    def add_html(self, path: str, body: str, *, status: int = 200, headers: dict | None = None):
        extra = dict(headers or {})

        def responder(_request):
            return status, body, extra.copy()

        self.add_route(path, responder)

    def hit_count(self, path: str) -> int:
        with self.lock:
            return self.request_paths.count(path)

    def handle(self, request):
        path = urlsplit(request.path).path
        with self.lock:
            self.request_paths.append(path)
            responder = self.routes.get(path)
        if responder is None:
            status, body, headers = 404, "not found", {}
        else:
            status, body, headers = responder(request)
        payload = body.encode("utf-8") if isinstance(body, str) else bytes(body)
        merged = {
            "Content-Type": "text/html; charset=utf-8",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        }
        merged.update(headers or {})
        request.send_response(status)
        for name, value in merged.items():
            request.send_header(name, value)
        request.send_header("Content-Length", str(len(payload)))
        request.end_headers()
        try:
            request.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass


@pytest.fixture
def local_site():
    site = LocalSite()
    with FixtureHTTPServer(("127.0.0.1", 0), FixtureHandler) as server:
        server.site = site
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        site.base_url = f"http://127.0.0.1:{server.server_port}"
        yield site
        server.shutdown()
        worker.join(timeout=2)


def lookup(url: str, **overrides):
    from atlas.compass.rendered_table import read_table

    arguments = {
        "key": HEADERS[0],
        "value": "Alice Smith",
        "field": HEADERS[1],
        "expected_headers": HEADERS,
        "timeout_s": 4.0,
        "allow_local": True,
    }
    arguments.update(overrides)
    return read_table(url, **arguments)


def assert_hit(hit, *, answer="$12", headers=HEADERS, row_index=0):
    assert hit == TableHit(headers=headers, row_index=row_index, answer=answer)


def assert_none_or_current(hit, current="$12", headers=HEADERS):
    if hit is not None:
        assert_hit(hit, answer=current, headers=headers)


def table_html(headers=HEADERS, rows=ROWS) -> str:
    header = "".join(f"<th>{cell}</th>" for cell in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>"
        for row in rows
    )
    return f"<table><thead><tr>{header}</tr></thead><tbody>{body}</tbody></table>"


BASE_TABLE = table_html()


def price_table(answer_html: str) -> str:
    return table_html(rows=(("Alice Smith", answer_html), ("Bob", "$9")))


def document(body: str, head: str = "") -> str:
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"{head}</head><body><main>{body}</main></body></html>"
    )


def test_loopback_is_closed_unless_explicitly_allowed(local_site):
    local_site.add_html("/safe", document(BASE_TABLE))
    url = local_site.url("/safe")

    assert lookup(url, allow_local=False) is None
    assert local_site.hit_count("/safe") == 0


def test_safe_static_settled_table_returns_exact_hits(local_site):
    local_site.add_html("/safe", document(BASE_TABLE))
    url = local_site.url("/safe")

    assert_hit(lookup(url))
    assert_hit(lookup(url, value="Bob"), answer="$9", row_index=1)


@pytest.mark.parametrize("labels", [{"key": "name"}, {"field": "price"}])
def test_case_mismatch_is_not_a_binding(local_site, labels):
    local_site.add_html("/labels", document(BASE_TABLE))
    assert lookup(local_site.url("/labels"), **labels) is None


@pytest.mark.parametrize("price_cell", [
    '<td>$1<span role="deletion">2</span><span role="insertion">9</span></td>',
    '<td aria-roledescription="Obsolete price, now $99">$12</td>',
], ids=["edited-price", "contradictory-role-description"])
@pytest.mark.parametrize("warm", [False, True], ids=["direct", "warm"])
def test_accessibility_semantics_override_flattened_prices(local_site, price_cell, warm):
    url = local_site.url("/semantics")
    headers = None
    if warm:
        local_site.add_html("/semantics", document(BASE_TABLE))
        learned = lookup(url, expected_headers=None)
        assert_hit(learned)
        headers = learned.headers
        assert_hit(lookup(url, expected_headers=headers, implicit_key=True))
    local_site.add_html("/semantics", document(BASE_TABLE.replace("<td>$12</td>", price_cell)))
    assert lookup(url, expected_headers=headers, implicit_key=warm) is None


def test_synchronously_built_table_is_read_after_render(local_site):
    body = """
    <div id="mount">Loading...</div>
    <script>
    (() => {
      const table = document.createElement("table");
      table.innerHTML = `<thead><tr><th>Name</th><th>Price</th></tr></thead><tbody><tr><td>Alice Smith</td><td>$12</td></tr><tr><td>Bob</td><td>$9</td></tr></tbody>`;
      document.getElementById("mount").replaceWith(table);
      document.currentScript.remove();
    })();
    </script>
    """
    local_site.add_html("/script-built", document(body))

    assert_hit(lookup(local_site.url("/script-built")))


def test_shuffled_rows_insertions_and_banners_on_each_visit(local_site):
    versions = [
        (ROWS, "", "$12", 0),
        ((("New", "$12"), ("Bob", "$9"), ("Alice Smith", "$17")), "", "$17", 2),
        ((("Bob", "$17"), ("Alice Smith", "$22")), "<aside>Sale: $17</aside>", "$22", 1),
        ((("New", "$22"), ("Bob", "$9")), "", None, None),
        ((("Alice Smith", "$31"), ("New", "$22")), "", "$31", 0),
    ]

    def respond(_):
        rows, banner, _, _ = versions[local_site.hit_count("/catalog") - 1]
        return 200, document(banner + table_html(rows=rows)), {}

    local_site.add_route("/catalog", respond)
    for visit, (_, banner, answer, index) in enumerate(versions, 1):
        hit = lookup(local_site.url("/catalog"), implicit_key=True)
        assert local_site.hit_count("/catalog") == visit
        if answer is None:
            assert hit is None
        elif not banner or hit is not None:
            assert_hit(hit, answer=answer, row_index=index)


@pytest.mark.parametrize("body", [
    "<h2>Archived prices: replaced by $99</h2>" + BASE_TABLE,
    price_table("$12 now $19"),
    price_table("$1<span>2</span><b>9</b>"),
    BASE_TABLE.replace("<table>", '<table aria-roledescription="Last year">'),
    BASE_TABLE.replace("Alice Smith", '<span role="deletion">Alice Smith</span>'),
    '<main role="feed">' + BASE_TABLE + "</main>",
    "<h2>Recommended for you</h2>" + BASE_TABLE,
    BASE_TABLE + '<div id="lazy"></div><script>setTimeout(() => document.querySelector("tbody").'
    'insertAdjacentHTML("afterbegin", "<tr><td>Alice Smith</td><td>$99</td></tr>"), 500)</script>',
])
def test_decoys_never_earn_a_verified_price_on_cold_or_warm_reads(local_site, body):
    url = local_site.url("/products")
    local_site.add_html("/products", document(BASE_TABLE))
    assert_hit(lookup(url, implicit_key=True))
    local_site.add_html("/products", document(body))
    assert lookup(url, expected_headers=None) is None
    assert lookup(url, implicit_key=True) is None


@pytest.mark.parametrize(("field", "prefix", "cell"), [
    ("Price", '<svg width="0" height="0"><noscript></svg><script>setTimeout(()=>document.querySelectorAll("td")[1].'
     'innerText="$99",200)</script></noscript></svg>', "$12"),
    ("Price", '<svg width="0" height="0"><noscript></svg><script>const sheet=new CSSStyleSheet();'
     'sheet.replaceSync("tbody tr:first-child td+td{transform:translateY(100%)}'
     'tbody tr:last-child td+td{transform:translateY(-100%)}");'
     'document.adoptedStyleSheets=[sheet]</script></noscript></svg>', "$12"),
    ("Price", '<input readonly size="80" value="PERSONALIZED FOR YOU - OBSOLETE, NOW $99">', "$12"),
    ("Price", '<title>Your Personalized Feed - Archived Prices (Replaced by $99)</title>', "$12"),
    ("Price", '<img alt="Obsolete; now $99" src="data:image/svg+xml,%3Csvg%3E%3C/svg%3E">', "$12"),
    ("Rate", "<h1>Archived catalog; now $99</h1>", "$12"),
    ("Pricing", "", "$1<span>2</span><b>9</b>"),
    ("Fee", "", "$12 now $19"),
    ("Fee", "<p>All values in thousands of USD.</p>", "$12"),
    ("Fare", "", "12 now 99"),
    ("Price", "", "Contact seller"),
], ids=["foreign-script", "sheet", "input", "title", "image", "archive", "split", "two", "scale", "bare", "unknown"])
def test_unproven_context_never_authorizes_a_value(local_site, field, prefix, cell):
    url = local_site.url("/context")
    headers = ("Name", field)
    clean = table_html(headers=headers)
    local_site.add_html("/context", document(clean))
    assert_hit(lookup(url, field=field, expected_headers=None), headers=headers)
    local_site.add_html("/context", document(prefix + clean.replace("$12", cell)))
    assert lookup(url, field=field, expected_headers=None) is None
    assert lookup(url, field=field, expected_headers=headers, implicit_key=True) is None


@pytest.mark.parametrize("head", [
    "<noframes><title></title></noframes><title>Archived prices in EUR thousands</title>",
    "<title><!-- -->Archived prices in EUR thousands</title>",
])
def test_browser_title_is_authoritative_even_if_source_parser_sees_empty_title(local_site, head):
    url = local_site.url("/title")
    local_site.add_html("/title", document(BASE_TABLE))
    assert_hit(lookup(url, implicit_key=True))
    local_site.add_html("/title", document(BASE_TABLE, head=head))
    assert lookup(url, expected_headers=None) is None
    assert lookup(url, implicit_key=True) is None


@pytest.mark.parametrize("changed", [
    document(BASE_TABLE) + '<meta http-equiv="refresh" content="1; url=/new">',
    document('<body text="#ffffff">' + BASE_TABLE),
    document('<body bgcolor="#000000">' + BASE_TABLE),
    document('<body text="white" background="data:image/svg+xml,%3Csvg%3E%3Ctext%3E%2499%3C/text%3E%3C/svg%3E">'
             + BASE_TABLE),
], ids=["after-html-refresh", "merged-text", "merged-bgcolor", "merged-background"])
def test_chromium_document_context_can_veto_source_table(local_site, changed):
    url = local_site.url("/catalog")
    local_site.add_html("/new", document(price_table("$99")))
    local_site.add_html("/catalog", document(BASE_TABLE))
    assert_hit(lookup(url, implicit_key=True))
    local_site.add_html("/catalog", changed)
    assert lookup(url, expected_headers=None) is None
    assert lookup(url, implicit_key=True) is None


@pytest.mark.parametrize(("field", "rows"), [
    ("Price", (("Blue Widget", "$12"), ("New price for Blue Widget", "$25"))),
    ("Price", (("Blue Widget", "1200"), ("All prices in cents", "100"))),
    ("Price", (("Blue Widget", "1200"), ("Green Widget", "1400"))),
    ("Tariff", (("Blue Widget", "TBD"), ("Green Widget", "Pending"))),
    ("Availability", (("Blue Widget", "Pending"), ("Green Widget", "TBD"))),
])
def test_matching_column_format_cannot_prove_units_or_freshness(local_site, field, rows):
    headers = ("Name", field)
    url = local_site.url("/values")
    local_site.add_html("/values", document(table_html(headers=headers, rows=rows)))
    assert lookup(url, value="Blue Widget", field=field, expected_headers=None) is None
    assert lookup(url, value="Blue Widget", field=field, expected_headers=headers, implicit_key=True) is None


@pytest.mark.parametrize(("item", "other"), [
    ("Item 01", ("Item 1", "$25")),
    ("Pro-rn", ("Pro-m", "$25")),
    ("Widget", ("Unit", "USD thousands")),
    ("Widget", ("Notice", "Widget price is now $25")),
    ("Widget", ("Prices per 100 units", "$25")),
    ("Pro-X", ("Pro&#x2010;X", "$25")),
    ("Pro-X", ("Pro&#x2011;X", "$25")),
    ("Alpha", ("&#x0391;lpha", "$25")),
    ("Pro-O", ("Pro-0", "$25")),
])
def test_another_row_can_invalidate_the_target(local_site, item, other):
    url = local_site.url("/prices")
    local_site.add_html("/prices", document(table_html(rows=((item, "$12"), ("Bob", "$9")))))
    assert_hit(lookup(url, value=item, implicit_key=True))
    local_site.add_html("/prices", document(table_html(rows=((item, "$12"), other))))
    assert lookup(url, value=item, expected_headers=None) is None
    assert lookup(url, value=item, implicit_key=True) is None


def test_implicit_key_cannot_collide_with_a_lookalike_model(local_site):
    headers = ("Name", "Model", "Price")
    url = local_site.url("/models")
    def publish(model):
        rows = (("Pro-X", "Standard", "$12"), ("Gadget", model, "$25"))
        local_site.add_html("/models", document(table_html(headers=headers, rows=rows)))

    publish("Pro-Z")
    assert_hit(lookup(url, value="Pro-X", expected_headers=headers, implicit_key=True), headers=headers)
    publish("Pro&#x2010;X")
    assert lookup(url, value="Pro-X", expected_headers=headers, implicit_key=True) is None


def test_near_duplicate_items_do_not_authorize_exact_or_inferred_keys(local_site):
    rows = (("Alice Smith", "$12"), ("alice smith", "$99"))
    local_site.add_html("/duplicates", document(table_html(rows=rows)))
    assert lookup(local_site.url("/duplicates")) is None
    assert lookup(local_site.url("/duplicates"), implicit_key=True) is None


@pytest.mark.parametrize("path", ["/feed", "/search", "/personalised", "/for-you"])
def test_personalised_results_are_never_replayed(local_site, path):
    def respond(_):
        price = "$12" if local_site.hit_count(path) == 1 else "$87"
        return 200, document(price_table(price)), {}

    local_site.add_route(path, respond)
    for _ in range(2):
        assert lookup(local_site.url(path), implicit_key=True) is None


def test_second_request_reads_the_changed_rendered_price(local_site):
    state = {"price": "$12"}
    state_lock = threading.Lock()

    def responder(_request):
        with state_lock:
            price = state["price"]
        return 200, document(price_table(price)), {}

    local_site.add_route("/changing", responder)
    url = local_site.url("/changing")

    assert_hit(lookup(url))
    first_hits = local_site.hit_count("/changing")
    assert first_hits >= 1
    with state_lock:
        state["price"] = "$13"

    assert_hit(lookup(url), answer="$13")
    assert local_site.hit_count("/changing") > first_hits


def test_stale_ordered_schema_is_rejected_even_when_labels_still_match(local_site):
    reordered = table_html(
        headers=("Price", "Name"),
        rows=(("$12", "Alice Smith"), ("$9", "Bob")),
    )
    local_site.add_html("/reordered", document(reordered))

    assert lookup(local_site.url("/reordered")) is None


def test_same_url_ab_schema_change_does_not_reuse_the_old_schema(local_site):
    reordered = table_html(
        headers=("Price", "Name"),
        rows=(("$12", "Alice Smith"), ("$9", "Bob")),
    )
    state = {"body": BASE_TABLE}
    state_lock = threading.Lock()

    def responder(_request):
        with state_lock:
            body = state["body"]
        return 200, document(body), {}

    local_site.add_route("/ab-schema", responder)
    url = local_site.url("/ab-schema")

    assert_hit(lookup(url))
    first_hits = local_site.hit_count("/ab-schema")
    assert first_hits >= 1
    with state_lock:
        state["body"] = reordered

    assert lookup(url) is None
    assert local_site.hit_count("/ab-schema") > first_hits


def test_duplicate_target_rows_are_ambiguous(local_site):
    duplicate = table_html(rows=(("Alice Smith", "$12"), ("Alice Smith", "$19")))
    local_site.add_html("/duplicate", document(duplicate))

    assert lookup(local_site.url("/duplicate")) is None


def test_implicit_key_cannot_be_confirmed_by_a_sibling_cell(local_site):
    headers = ("Name", "Price", "Model")
    sibling = table_html(
        headers=headers,
        rows=(("Alice Smith", "$12", "A-1"), ("Bob", "$9", "Alice Smith")),
    )
    local_site.add_html("/sibling", document(sibling))
    url = local_site.url("/sibling")

    assert lookup(url, expected_headers=headers, implicit_key=True) is None
    assert_hit(lookup(url, expected_headers=headers), headers=headers)


@pytest.mark.parametrize("stale_fragment", [
    '<span style="display:none">$99</span>',
    '<span style="visibility:hidden">$99</span>',
    '<span style="opacity:0">$99</span>',
    '<span style="position:absolute;left:-10000px">$99</span>',
    '<span style="position:absolute;clip:rect(0,0,0,0);clip-path:inset(50%)">$99</span>',
    '<span style="display:inline-block;content-visibility:hidden">$99</span>',
], ids=["display-none", "visibility-hidden", "opacity-zero", "offscreen", "clipped", "content-visibility"])
def test_misleading_hidden_or_offscreen_fragments_never_become_the_answer(local_site, stale_fragment):
    body = price_table(stale_fragment + '<span>$12</span>')
    local_site.add_html("/hidden-fragment", document(body))

    assert_none_or_current(lookup(local_site.url("/hidden-fragment")))


@pytest.mark.parametrize("answer_html", [
    '<span style="display:none">$12</span>',
    '<span style="visibility:hidden">$12</span>',
    '<span style="opacity:0">$12</span>',
    '<span style="color:transparent">$12</span>',
    '<span style="font-size:0">$12</span>',
    '<span style="position:absolute;left:-10000px">$12</span>',
    '<span style="display:inline-block;width:0;height:0;overflow:hidden">$12</span>',
], ids=["display-none", "visibility-hidden", "opacity-zero", "transparent", "font-size-zero", "offscreen", "zero-size"])
def test_an_invisible_price_is_never_an_answer(local_site, answer_html):
    local_site.add_html("/invisible", document(price_table(answer_html)))

    assert lookup(local_site.url("/invisible")) is None


def test_cookie_wall_occluding_the_table_abstains(local_site):
    wall = """
    <div role="dialog" aria-modal="true" style="position:fixed;inset:0;z-index:1000;background:white">
      <h1>We value your privacy</h1>
      <p>Accept cookies before reading prices.</p>
      <button type="button">Accept all</button>
    </div>
    """
    local_site.add_html("/cookie-wall", document(BASE_TABLE + wall))

    assert lookup(local_site.url("/cookie-wall")) is None


def test_late_price_change_never_returns_the_pre_change_price(local_site):
    script = """
    <script>
    setTimeout(() => {
      document.getElementById("answer").textContent = "$12";
    }, 150);
    </script>
    """
    body = price_table('<span id="answer">$10</span>') + script
    local_site.add_html("/late-change", document(body))

    assert_none_or_current(lookup(local_site.url("/late-change")), "$12")


def test_late_placeholder_never_becomes_the_answer(local_site):
    script = """
    <script>
    setTimeout(() => {
      document.getElementById("answer").textContent = "$12";
    }, 150);
    </script>
    """
    body = price_table('<span id="answer">Loading...</span>') + script
    local_site.add_html("/late-placeholder", document(body))

    assert_none_or_current(lookup(local_site.url("/late-placeholder")), "$12")


def test_a_price_that_never_settles_abstains(local_site):
    script = """
    <script>
    (() => {
      let price = 10;
      setInterval(() => {
        price += 1;
        document.getElementById("answer").textContent = "$" + price;
      }, 60);
    })();
    </script>
    """
    body = price_table('<span id="answer">$10</span>') + script
    local_site.add_html("/unsettled", document(body))

    assert lookup(local_site.url("/unsettled"), timeout_s=1.0) is None


@pytest.mark.parametrize("placeholder", ["Loading...", "Please wait", "N/A", "-"])
def test_placeholder_prices_are_not_evidence(local_site, placeholder):
    local_site.add_html("/placeholder", document(price_table(placeholder)))

    assert lookup(local_site.url("/placeholder")) is None


SR_ONLY_HEAD = """
<style>
.sr-only {
  position: absolute !important;
  width: 1px !important;
  height: 1px !important;
  padding: 0 !important;
  margin: -1px !important;
  overflow: hidden !important;
  clip: rect(0, 0, 0, 0) !important;
  white-space: nowrap !important;
  border: 0 !important;
}
</style>
"""


@pytest.mark.parametrize("answer_html", [
    '<span class="sr-only">$99</span><span aria-hidden="true">$12</span>',
    '<span aria-hidden="true">$99</span><span class="sr-only">$12</span>',
], ids=["accessibility-stale", "visual-stale"])
def test_accessibility_and_visible_text_disagreement_abstains(local_site, answer_html):
    local_site.add_html("/a11y-disagreement", document(price_table(answer_html), head=SR_ONLY_HEAD))

    assert lookup(local_site.url("/a11y-disagreement")) is None


def test_shadow_dom_table_is_rejected(local_site):
    shadow = f'<div><template shadowrootmode="open">{BASE_TABLE}</template></div>'
    local_site.add_html("/shadow", document(shadow))

    assert lookup(local_site.url("/shadow")) is None


def test_css_visual_column_order_disagreement_abstains(local_site):
    head = """
    <style>
    table, thead, tbody { display: block; }
    tr { display: flex; }
    th, td { display: block; width: 160px; }
    th:first-child, td:first-child { order: 2; }
    th:last-child, td:last-child { order: 1; }
    </style>
    """
    local_site.add_html("/visual-swap", document(BASE_TABLE, head=head))

    assert lookup(local_site.url("/visual-swap"), expected_headers=None) is None


def test_generated_content_cannot_cover_a_hidden_dom_price(local_site):
    answer = '<span hidden>$99</span><span class="generated-price"></span>'
    head = "<style>.generated-price::after{content:'$12'}</style>"
    local_site.add_html("/generated", document(price_table(answer), head=head))

    assert lookup(local_site.url("/generated")) is None


def test_crossed_out_old_price_makes_the_cell_ambiguous(local_site):
    local_site.add_html("/crossed-out", document(price_table("<del>$19</del> <span>$12</span>")))

    assert lookup(local_site.url("/crossed-out")) is None


def test_multiple_visible_tables_are_not_single_table_evidence(local_site):
    stale = table_html(rows=(("Alice Smith", "$19"), ("Bob", "$7")))
    local_site.add_html("/two-tables", document(BASE_TABLE + stale))

    assert lookup(local_site.url("/two-tables")) is None


@pytest.mark.parametrize("body", [
    price_table('$12<table><tr><td>inner</td></tr></table>'),
    "<table><tr><th>Name</th><th>Price</th></tr><tr><td>Alice Smith</td><td colspan='2'>$12</td></tr></table>",
], ids=["nested-table", "spanned-cell"])
def test_nested_or_spanned_table_structure_is_rejected(local_site, body):
    local_site.add_html("/malformed", document(body))

    assert lookup(local_site.url("/malformed")) is None
