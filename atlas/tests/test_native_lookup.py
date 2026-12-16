"""Paired positive, adversarial, and metamorphic offline tests for Compass native_lookup (v2).

Uses a real local HTTP server serving actual HTML, external CSS stylesheets, and scripts
into fresh Chromium contexts (never stripping CSS or mocking the renderer).
"""
from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from atlas.compass.native_lookup import (
    LookupTrace,
    NativeLookupResult,
    RankedBinding,
    TableBinding,
    _check_quantity_and_context,
    _classify_live_personalization,
    is_personalized_page,
    native_lookup,
    parse_strict_lookup_query,
)
from eval.native_lookup_bench import (
    _IsolatedWorkerClient,
    _enforce_zero_llm_runtime,
    _grade_task,
    _independent_ranked_reference,
    _independent_table_reference,
)


class LocalWeb:
    def __init__(self):
        self.routes: dict[str, tuple[int, str, bytes, dict[str, str]]] = {}
        self.requests: list[str] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                outer.requests.append(self.path)
                entry = outer.routes.get(self.path)
                if entry is None:
                    self.send_error(404)
                    return
                status, mime, body, headers = entry
                self.send_response(status)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(body)))
                for k, v in headers.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def add(
        self,
        path: str,
        body: str,
        *,
        mime: str = "text/html; charset=utf-8",
        status: int = 200,
        headers: dict[str, str] | None = None,
    ) -> str:
        self.routes[path] = (status, mime, body.encode("utf-8"), headers or {})
        return self.base + path

    def close(self):
        self.server.shutdown()
        self.thread.join(timeout=5)


@pytest.fixture(scope="module")
def site():
    web = LocalWeb()
    try:
        yield web
    finally:
        web.close()


def _ask(url: str, field: str, key: str, value: str, **kwargs):
    q = f'On {url}, what is the "{field}" for "{key}" = "{value}"?'
    kwargs.setdefault("settle_ms", 80)
    return native_lookup(q, allow_local=True, **kwargs)


def test_strict_query_parser_supports_quoted_literals_and_rejects_aggregations_even_with_quotes():
    q = parse_strict_lookup_query('On https://docs.example.org/ref, what is the "Enum Name" for Code = "404"?')
    assert q is not None and q.field == "Enum Name" and q.key == "Code" and q.value == "404"
    q2 = parse_strict_lookup_query('On https://docs.example.org/mime, what is the Extension for "Media Type" = "text/html"?')
    assert q2 is not None and q2.value == "text/html"
    for bad in (
        "On https://docs.example.org/ref, what is the average Price for Name = Alice?",
        'On https://docs.example.org/ref, what is the average Price for Name = "Alice"?',
        'On https://docs.example.org/ref, what is the Price for total Name = "Alice"?',
        'On https://docs.example.org/ref, what is the the Price for Name = "Alice"?',
        'On https://docs.example.org/ref, what is the Field.Name for Name = "Alice"?',
        'On https://docs.example.org/ref, what is the section--name for Name = "Alice"?',
        "On https://docs.example.org/ref, buy and return the Price for Name = Alice",
        "On https://docs.example.org/ref, what is the Name for Name = Alice?",
    ):
        assert parse_strict_lookup_query(bad) is None


def test_styled_multi_table_competing_schemas_and_stylesheet_failure(site):
    site.add(
        "/ok.css",
        "body { font-family: sans-serif; color: #111; background: #fff; } "
        "table { border-collapse: collapse; } td, th { padding: 4px 8px; }",
        mime="text/css",
    )
    html = """<!doctype html><html><head><title>HTTP Reference</title><link rel="stylesheet" href="/ok.css"></head>
    <body>
      <nav><a href="/home">Home</a> <a href="/docs">Docs</a></nav>
      <h1>HTTP Status Reference</h1>
      <table><thead><tr><th>Method</th><th>Safe</th></tr></thead>
        <tbody><tr><td>GET</td><td>Yes</td></tr></tbody></table>
      <table class="ref"><thead><tr><th>Code</th><th>Enum Name</th><th>Details</th></tr></thead>
        <tbody>
          <tr><td><code>200</code></td><td><a href="/ok"><code>OK</code></a></td><td>Request succeeded</td></tr>
          <tr><td><code>404</code></td><td><code>NOT_FOUND</code></td><td>Resource missing</td></tr>
        </tbody></table>
    </body></html>"""
    url = site.add("/styled-multi", html)
    captured = []
    res = _ask(url, "Enum Name", "Code", "404", document_observer=captured.append)
    assert res.status == "answer" and res.answer == "NOT_FOUND"
    assert isinstance(res.binding, TableBinding)
    assert res.binding.ax_verified and res.binding.visibility_verified and res.binding.stability_verified
    assert res.binding.reusable is True
    assert res.trace.stylesheets_requested == 1 and res.trace.stylesheets_loaded == 1 and res.trace.stylesheets_failed == 0
    assert res.trace.candidate_tables == 2 and res.trace.matching_tables == 1
    assert len(captured) == 1 and b"NOT_FOUND" in captured[0]["body"]

    # Competing hidden <th> table -> MUST REJECT.
    competing_hidden = html.replace(
        "</body>",
        "<table hidden><tr><th>Code</th><th>Enum Name</th></tr><tr><td>404</td><td>NOT_FOUND</td></tr></table></body>",
    )
    bad1 = _ask(site.add("/styled-competing-hidden", competing_hidden), "Enum Name", "Code", "404")
    assert bad1.status == "abstained" and bad1.reason == "ambiguous_competing_table"

    # Competing <td>-header same-schema table -> MUST REJECT (Astra P0 #4).
    competing_td = html.replace(
        "</body>",
        "<table><tr><td>Code</td><td>Enum Name</td></tr><tr><td>404</td><td>OTHER</td></tr></table></body>",
    )
    bad2 = _ask(site.add("/styled-competing-td", competing_td), "Enum Name", "Code", "404")
    assert bad2.status == "abstained" and bad2.reason == "ambiguous_competing_table"

    # Competing grouped-header same-schema table -> MUST REJECT (Astra P0 #4).
    competing_grouped = html.replace(
        "</body>",
        '<table><thead><tr><th colspan="2">Legacy Codes</th></tr><tr><th>Code</th><th>Enum Name</th></tr></thead>'
        "<tbody><tr><td>404</td><td>LEGACY</td></tr></tbody></table></body>",
    )
    bad3 = _ask(site.add("/styled-competing-grouped", competing_grouped), "Enum Name", "Code", "404")
    assert bad3.status == "abstained" and bad3.reason == "ambiguous_competing_table"

    # Missing stylesheet -> MUST REJECT with exact single count.
    broken_css = html.replace("/ok.css", "/missing-404.css")
    res_css = _ask(site.add("/broken-css", broken_css), "Enum Name", "Code", "404")
    assert res_css.status == "abstained" and res_css.reason == "stylesheet_load_failed"
    assert res_css.trace.stylesheets_requested == 1 and res_css.trace.stylesheets_failed == 1


def test_long_scrolled_table_below_fold_and_all_key_literals_checked(site):
    rows = "\n".join(f"<tr><td>ITEM-{i:03d}</td><td>VAL-{i:03d}</td></tr>" for i in range(1, 130))
    html = f"""<!doctype html><html><head><title>Long Table</title></head><body>
      <div style="height: 1100px">Long introduction above the table</div>
      <table><thead><tr><th>Code</th><th>Value</th></tr></thead><tbody>{rows}</tbody></table>
    </body></html>"""
    url = site.add("/long-table", html)
    res = _ask(url, "Value", "Code", "ITEM-115")
    assert res.status == "answer" and res.answer == "VAL-115" and isinstance(res.binding, TableBinding)
    assert res.binding.row_index == 114

    # Hidden duplicate row -> MUST REJECT.
    hidden_row = html.replace("</tbody>", '<tr style="display:none"><td>ITEM-115</td><td>FAKE</td></tr></tbody>')
    res_hid = _ask(site.add("/long-table-hidden", hidden_row), "Value", "Code", "ITEM-115")
    assert res_hid.status == "abstained" and res_hid.reason in {"hidden_or_occluded", "ambiguous_duplicate_row"}

    # Invisible/zero-width character in a NON-WINNING key cell -> MUST REJECT (Astra P1 #11).
    bad_other_key = html.replace("<td>ITEM-002</td>", "<td>ITEM-\u200b002</td>")
    res_zw = _ask(site.add("/long-table-zw", bad_other_key), "Value", "Code", "ITEM-115")
    assert res_zw.status == "abstained" and res_zw.reason == "invalid_key_literal"


@pytest.mark.parametrize(
    "name,css,extra_html,expected_reasons",
    [
        ("same_color_inherited_bg", "div.wrap { background: #222; } td { color: #222; background: transparent; }", "", {"hidden_or_occluded"}),
        ("low_wcag_contrast", "div.wrap { background: #777; } td.val { color: #999; }", "", {"hidden_or_occluded"}),
        ("cumulative_opacity", ".op1, .op2, .op3 { opacity: 0.5; }", "", {"hidden_or_occluded"}),
        ("css_transform_scale", "td.val { display: inline-block; transform: scale(0.05); }", "", {"hidden_or_occluded"}),
        ("rtl_direction", "table { direction: rtl; }", "", {"hidden_or_occluded"}),
        ("mix_blend_mode", "td.val { mix-blend-mode: difference; }", "", {"hidden_or_occluded"}),
        ("ancestor_strikethrough", "tr.old { text-decoration: line-through; }", "", {"pseudo_content_or_formatting"}),
        ("pseudo_after_content", 'td.val::after { content: " (deprecated)"; }', "", {"pseudo_content_or_formatting"}),
        ("overflow_clipped", "td.val { display: block; width: 6px; overflow: hidden; white-space: nowrap; }", "", {"hidden_or_occluded"}),
        ("pointer_events_none_overlay", ".veil { position: fixed; inset: 0; background: rgba(255,255,255,0.95); pointer-events: none; z-index: 99; }", '<div class="veil"></div>', {"hidden_or_occluded"}),
        ("open_modal_dialog", "", '<dialog open style="position:fixed;top:10px;left:10px">Accept cookies</dialog>', {"hidden_or_occluded"}),
        ("visual_column_swap", "table, thead, tbody { display: block; } tr { display: flex; } tbody tr { flex-direction: row-reverse; }", "", {"visual_order_mismatch", "ax_mismatch"}),
        ("tiny_font", "td.val { font-size: 3px; }", "", {"hidden_or_occluded"}),
    ],
)
def test_adversarial_css_visibility_and_occlusion_traps_are_rejected(site, name, css, extra_html, expected_reasons):
    html = f"""<!doctype html><html><head><title>{name}</title><style>{css}</style></head><body>
      <div class="wrap"><div class="op1"><div class="op2"><div class="op3">
        <table><thead><tr><th>Company</th><th>Country</th></tr></thead>
          <tbody><tr class="old"><td>Acme</td><td class="val">Germany</td></tr></tbody></table>
      </div></div></div></div>{extra_html}
    </body></html>"""
    url = site.add(f"/trap-{name}", html)
    res = _ask(url, "Country", "Company", "Acme")
    assert res.status == "abstained", f"{name} should abstain, got {res}"
    assert res.reason in expected_reasons, f"{name}: {res.reason}"


def test_accessibility_conflicts_are_rejected_while_clean_ax_passes(site):
    clean = "<html><body><table><tr><th>Company</th><th>Country</th></tr><tr><td>Acme</td><td>Germany</td></tr></table></body></html>"
    assert _ask(site.add("/ax-clean", clean), "Country", "Company", "Acme").answer == "Germany"

    aria_override = clean.replace("<td>Germany</td>", '<td aria-label="France">Germany</td>')
    res1 = _ask(site.add("/ax-label", aria_override), "Country", "Company", "Acme")
    assert res1.status == "abstained" and res1.reason == "ax_mismatch"

    aria_desc = clean.replace("<td>Germany</td>", '<td aria-description="Actually France">Germany</td>')
    res2 = _ask(site.add("/ax-desc", aria_desc), "Country", "Company", "Acme")
    assert res2.status == "abstained" and res2.reason == "ax_mismatch"

    role_pres = clean.replace("<table>", '<table role="presentation">')
    res3 = _ask(site.add("/ax-pres", role_pres), "Country", "Company", "Acme")
    assert res3.status == "abstained" and res3.reason == "ax_mismatch"


def test_quantity_column_rules_row_order_independence_and_post_table_footnotes(site):
    good = """<html><body><table>
      <thead><tr><th>Item</th><th>Price</th></tr></thead>
      <tbody><tr><td>Widget A</td><td>$12.00</td></tr><tr><td>Widget B</td><td>$19.50</td></tr></tbody>
    </table></body></html>"""
    assert _ask(site.add("/qty-good", good), "Price", "Item", "Widget A").answer == "$12.00"

    # Homogeneous header-unit column -> MUST SUCCEED.
    hdr_unit_ok = """<html><body><table>
      <thead><tr><th>Item</th><th>Price (USD)</th></tr></thead>
      <tbody><tr><td>Widget A</td><td>12.00</td></tr><tr><td>Widget B</td><td>19.50</td></tr></tbody>
    </table></body></html>"""
    assert _ask(site.add("/qty-hdr-ok", hdr_unit_ok), "Price (USD)", "Item", "Widget A").answer == "12.00"

    # Header says USD, cell says EUR -> MUST REJECT (Astra P0 #5).
    hdr_mismatch = """<html><body><table>
      <thead><tr><th>Item</th><th>Price (USD)</th></tr></thead>
      <tbody><tr><td>Widget A</td><td>EUR 12</td></tr><tr><td>Widget B</td><td>USD 15</td></tr></tbody>
    </table></body></html>"""
    assert _ask(site.add("/qty-hdr-mismatch", hdr_mismatch), "Price (USD)", "Item", "Widget A").status == "abstained"
    assert _ask(site.add("/qty-hdr-mismatch-2", hdr_mismatch), "Price (USD)", "Item", "Widget B").status == "abstained"

    # Money header with mass unit -> MUST REJECT (Astra P0 #5).
    wrong_dim = """<html><body><table>
      <thead><tr><th>Item</th><th>Price</th></tr></thead>
      <tbody><tr><td>Widget A</td><td>12 kg</td></tr><tr><td>Widget B</td><td>15 kg</td></tr></tbody>
    </table></body></html>"""
    assert _ask(site.add("/qty-wrong-dim", wrong_dim), "Price", "Item", "Widget A").status == "abstained"

    # Mass (kg) with bare number in row 1 and '200 g' in row 2 -> BOTH rows MUST REJECT (Astra P0 #5).
    mixed_mass = """<html><body><table>
      <thead><tr><th>Item</th><th>Mass (kg)</th></tr></thead>
      <tbody><tr><td>Part A</td><td>12</td></tr><tr><td>Part B</td><td>200 g</td></tr></tbody>
    </table></body></html>"""
    url_mass = site.add("/qty-mixed-mass", mixed_mass)
    assert _ask(url_mass, "Mass (kg)", "Item", "Part A").status == "abstained"
    assert _ask(url_mass, "Mass (kg)", "Item", "Part B").status == "abstained"

    # Post-table footnote "USD millions" -> MUST REJECT (Astra P1 #8).
    post_scale = good.replace("</table>", "</table><p>Note: all figures are in USD millions.</p>")
    assert _ask(site.add("/qty-post-scale", post_scale), "Price", "Item", "Widget A").reason == "quantity_or_context_qualifier"

    # Post-table Errata notice -> MUST REJECT (Astra P1 #8).
    post_errata = good.replace("</table>", "</table><p>Errata: see revised 2027 schedule.</p>")
    assert _ask(site.add("/qty-post-errata", post_errata), "Price", "Item", "Widget A").reason == "stale_or_superseded_context"

    # Scale qualifier in caption -> MUST REJECT.
    scale = good.replace("<table>", "<table><caption>All figures in USD thousands</caption>")
    assert _ask(site.add("/qty-scale", scale), "Price", "Item", "Widget A").status == "abstained"

    # Mixed currencies -> MUST REJECT.
    mixed = good.replace("$19.50", "£19.50")
    assert _ask(site.add("/qty-mixed", mixed), "Price", "Item", "Widget A").status == "abstained"

    # Stale/archived notice -> MUST REJECT.
    stale = good.replace("<body>", '<body><div role="alert">Archived prices — superseded by 2027 catalog</div>')
    assert _ask(site.add("/qty-stale", stale), "Price", "Item", "Widget A").status == "abstained"

    # Lookalike collision (001 vs 1) -> MUST REJECT.
    look = """<html><body><table><tr><th>ID</th><th>Code</th></tr>
      <tr><td>001</td><td>ALPHA</td></tr><tr><td>1</td><td>BETA</td></tr></table></body></html>"""
    assert _ask(site.add("/lookalike", look), "Code", "ID", "001").status == "abstained"


def test_freshness_and_deterministic_monotonic_mutation_rejection(site):
    # Freshness: changed page returns new value immediately (zero answer cache).
    url = site.add("/fresh-val", "<html><body><table><tr><th>Key</th><th>Val</th></tr><tr><td>K1</td><td>FIRST</td></tr></table></body></html>")
    assert _ask(url, "Val", "Key", "K1").answer == "FIRST"
    site.add("/fresh-val", "<html><body><table><tr><th>Key</th><th>Val</th></tr><tr><td>K1</td><td>SECOND</td></tr></table></body></html>")
    assert _ask(url, "Val", "Key", "K1").answer == "SECOND"

    # Monotonic periodic mutation guarantees snap2 != snap1 across settle_ms=180 (non-flaky!).
    unstable = """<html><body><table><tr><th>Key</th><th>Val</th></tr><tr><td>K1</td><td id="v">TICK-0</td></tr></table>
      <script>let n = 0; setInterval(() => { document.getElementById('v').textContent = 'TICK-' + (++n); }, 35);</script></body></html>"""
    res = _ask(site.add("/unstable", unstable), "Val", "Key", "K1", settle_ms=180)
    assert res.status == "abstained" and res.reason in {"unstable_dom", "ax_mismatch"}


def test_generic_ranked_lists_ol_semantics_inventories_and_volatility_gate(site):
    # 1. Native <ol> starting at 1 -> verified RankedBinding + AX ListMarker!
    ol_items = "".join(f'<li><a href="/p/{i}">Article {i}</a> (<a href="/d/{i}">pub.org</a>)</li>' for i in range(1, 7))
    res_ol = _ask(site.add("/ranked-ol", f"<html><body><ol>{ol_items}</ol></body></html>"), "Title", "Rank", "3")
    assert res_ol.status == "answer" and res_ol.answer == "Article 3"
    assert isinstance(res_ol.binding, RankedBinding)
    assert res_ol.binding.series_kind == "ol_list" and res_ol.binding.observed_ordinal == "3."
    assert res_ol.binding.reusable is False and res_ol.binding.ax_verified is True

    # 2. <ol start="11"> -> rank 12 is second <li>, rank 1 does NOT exist! (Astra P0 #1)
    url_ol_start = site.add("/ranked-ol-start11", f'<html><body><ol start="11">{ol_items}</ol></body></html>')
    res_12 = _ask(url_ol_start, "Title", "Rank", "12")
    assert res_12.status == "answer" and res_12.answer == "Article 2"
    assert isinstance(res_12.binding, RankedBinding) and res_12.binding.observed_ordinal == "12."
    assert _ask(url_ol_start, "Title", "Rank", "1").status == "abstained"

    # 3. <ol reversed> and <ol start="0"> -> MUST REJECT (Astra P0 #1)
    assert _ask(site.add("/ranked-ol-rev", f"<html><body><ol reversed>{ol_items}</ol></body></html>"), "Title", "Rank", "1").status == "abstained"
    assert _ask(site.add("/ranked-ol-zero", f'<html><body><ol start="0">{ol_items}</ol></body></html>'), "Title", "Rank", "1").status == "abstained"

    # 4. Competing 3-item ranked list on same page -> MUST REJECT (Astra P0 #2)
    extra_ol = "<ol><li><a href='/x/1'>Side 1</a></li><li><a href='/x/2'>Side 2</a></li><li><a href='/x/3'>Side 3</a></li></ol>"
    res_comp = _ask(site.add("/ranked-ol-comp", f"<html><body><ol>{ol_items}</ol>{extra_ol}</body></html>"), "Title", "Rank", "3")
    assert res_comp.status == "abstained" and res_comp.reason == "ambiguous_competing_ranked_list"

    # 5. Sequential-ID inventory tables (both <th>-headed AND headerless multi-column) -> MUST REJECT (Astra P0 #2)
    inv_th = (
        "<html><body><table><thead><tr><th>ID</th><th>Product</th><th>Vendor</th></tr></thead><tbody>"
        + "".join(f'<tr><td>{i}</td><td>Widget {i}</td><td><a href="/v/{i}">Vendor {i}</a></td></tr>' for i in range(1, 7))
        + "</tbody></table></body></html>"
    )
    assert _ask(site.add("/inv-th", inv_th), "Title", "Rank", "2").status == "abstained"

    inv_multi_col = (
        "<html><body><table><tbody>"
        + "".join(f'<tr><td>{i}.</td><td><a href="/w/{i}">Widget {i}</a></td><td>Acme</td><td>$12</td></tr>' for i in range(1, 7))
        + "</tbody></table></body></html>"
    )
    assert _ask(site.add("/inv-multi", inv_multi_col), "Title", "Rank", "2").status == "abstained"

    # 6. Generic headerless ranked rows (independent layout, no site class names!)
    rows = ['<tr><td colspan="2">Pinned announcement (not ranked)</td></tr>']
    for i in range(1, 7):
        rows.append(
            f'<tr><td>{i}.</td>'
            f'<td><a href="/story-{i}" style="font-size:14px">Story Headline {i}</a> '
            f'<span style="font-size:11px">(<a href="/src-{i}">source{i}.org</a>)</span></td></tr>'
        )
    html = f"<html><body><table>{''.join(rows)}</table></body></html>"
    res = _ask(site.add("/ranked-rows", html), "Title", "Rank", "2")
    assert res.status == "answer" and res.answer == "Story Headline 2"
    assert isinstance(res.binding, RankedBinding) and res.binding.series_kind == "ranked_rows"

    # Duplicate rank -> MUST REJECT
    assert _ask(site.add("/ranked-dup", html.replace("<td>2.</td>", "<td>1.</td>")), "Title", "Rank", "1").status == "abstained"

    # Competing equal-size non-parenthesized links -> MUST REJECT
    ambig = html.replace("Story Headline 2</a>", 'Story Headline 2</a> <a href="/other" style="font-size:14px">Competing Title</a>')
    res_ambig = _ask(site.add("/ranked-ambig", ambig), "Title", "Rank", "2")
    assert res_ambig.status == "abstained" and res_ambig.reason == "ambiguous_ranked_title"

    # High-volatility route gate (Astra P1 #12): /feed is classified high volatility!
    url_feed = site.add("/feed", f"<html><body><ol>{ol_items}</ol></body></html>")
    res_default = _ask(url_feed, "Title", "Rank", "1", allow_volatile_one_shot=False)
    assert res_default.status == "abstained" and res_default.reason == "high_volatility_route_requires_one_shot_opt_in"
    assert res_default.trace.route_volatility == "high"
    res_opt = _ask(url_feed, "Title", "Rank", "1", allow_volatile_one_shot=True)
    assert res_opt.status == "answer" and res_opt.answer == "Article 1"
    assert res_opt.trace.route_volatility == "high" and res_opt.binding.reusable is False

    # Personalized feed page -> ALWAYS refused, even when allow_volatile_one_shot=True!
    pers = f"<html><body><p>Welcome back, Alice</p><ol>{ol_items}</ol></body></html>"
    res_pers = _ask(site.add("/feed-pers", pers), "Title", "Rank", "1", allow_volatile_one_shot=True)
    assert res_pers.status == "abstained" and res_pers.reason == "personalized_page"


def test_metamorphic_invariance_class_rename_row_reorder_and_unrelated_chrome(site):
    base = """<html><body><table><thead><tr><th>Code</th><th>Label</th></tr></thead><tbody>
      <tr><td>A1</td><td>Alpha</td></tr>
      <tr><td>B2</td><td>Beta</td></tr>
      <tr><td>C3</td><td>Gamma</td></tr>
    </tbody></table></body></html>"""
    variant = """<html><body>
      <header><nav><a href="/x">Home</a></nav></header>
      <table class="noise"><thead><tr><th>Other</th><th>Col</th></tr></thead><tbody><tr><td>1</td><td>2</td></tr></tbody></table>
      <table class="renamed-class-xyz"><thead><tr><th>Code</th><th>Label</th></tr></thead><tbody>
        <tr class="r3"><td>C3</td><td>Gamma</td></tr>
        <tr class="r1"><td>A1</td><td>Alpha</td></tr>
        <tr class="r2"><td>B2</td><td>Beta</td></tr>
      </tbody></table>
    </body></html>"""
    r1 = _ask(site.add("/meta-1", base), "Label", "Code", "B2")
    r2 = _ask(site.add("/meta-2", variant), "Label", "Code", "B2")
    assert r1.status == "answer" and r2.status == "answer"
    assert r1.answer == r2.answer == "Beta"


def test_personalization_restores_full_for_you_veto_and_settle_zero_rejected(site):
    for marker in ("For you", "Picked for you", "Recommended for you", "Your account"):
        assert is_personalized_page(marker) is True
    url = site.add("/clean-ref", "<html><body><table><tr><th>K</th><th>V</th></tr><tr><td>A</td><td>1</td></tr></table></body></html>")
    res_zero = _ask(url, "V", "K", "A", settle_ms=0)
    assert res_zero.status == "abstained" and res_zero.reason == "invalid_settle_window"


def test_quantity_bare_header_units_and_unresolved_units_rejected(site):
    # Bare header unit ("Price USD") with mismatched currency -> MUST REJECT (Astra P0 #5)
    bare_hdr = """<html><body><table>
      <thead><tr><th>Item</th><th>Price USD</th></tr></thead>
      <tbody><tr><td>A</td><td>EUR 12</td></tr><tr><td>B</td><td>EUR 15</td></tr></tbody>
    </table></body></html>"""
    assert _ask(site.add("/qty-bare-hdr", bare_hdr), "Price USD", "Item", "A").status == "abstained"

    # Unrecognized units ("12 lb", "13 oz") under measure header -> MUST REJECT (Astra P0 #5)
    unknown_units = """<html><body><table>
      <thead><tr><th>Item</th><th>Mass</th></tr></thead>
      <tbody><tr><td>A</td><td>12 lb</td></tr><tr><td>B</td><td>13 oz</td></tr></tbody>
    </table></body></html>"""
    res_unk = _ask(site.add("/qty-unknown-unit", unknown_units), "Mass", "Item", "A")
    assert res_unk.status == "abstained" and res_unk.reason == "unresolved_quantity_unit"


def test_stylesheet_redirect_to_html_notfound_fails_closed(site):
    site.add("/notfound.html", "<html><body>Not found</body></html>", mime="text/html; charset=utf-8", status=200)
    site.add("/redir.css", "", mime="text/plain", status=302, headers={"Location": "/notfound.html"})
    html = (
        '<html><head><link rel="stylesheet" href="/redir.css"></head>'
        "<body><table><tr><th>Code</th><th>Val</th></tr><tr><td>1</td><td>OK</td></tr></table></body></html>"
    )
    res = _ask(site.add("/css-redir-html", html), "Val", "Code", "1")
    assert res.status == "abstained" and res.reason == "stylesheet_load_failed"
    assert res.trace.stylesheets_requested == 1 and res.trace.stylesheets_loaded == 0 and res.trace.stylesheets_failed == 1


def test_ranked_physical_coordinates_with_hidden_leading_item(site):
    # Leading hidden <li> must NOT misalign physical DOM index between discovery and CDP!
    lis = ['<li style="display:none"><a href="/hid">Hidden</a></li>'] + [
        f'<li><a href="/p/{i}">Item {i}</a></li>' for i in range(1, 7)
    ]
    res = _ask(site.add("/ol-hidden-lead", f"<html><body><ol>{''.join(lis)}</ol></body></html>"), "Title", "Rank", "2")
    assert res.status == "answer" and res.answer == "Item 2"
    assert isinstance(res.binding, RankedBinding) and res.binding.item_index == 2


def test_independent_grader_rejects_every_single_field_corruption_and_competitor():
    url = "https://example.org/ref"
    good_trace = LookupTrace(
        url=url, final_url=url, http_status=200, document_bytes=200, route_volatility="low",
        resource_policy="test", stylesheets_requested=1, stylesheets_loaded=1, stylesheets_failed=0,
        candidate_tables=1, matching_tables=1, elapsed_ms=10.0, error_category=None, rejection_reason=None,
    )

    # 1. Ranked single-field corruptions (each field mutated independently while answer matches!)
    ranked_html = (
        "<html><body><table>"
        + "".join(f'<tr><td>{i}.</td><td><a href="/s/{i}">Story {i}</a></td></tr>' for i in range(1, 7))
        + "</table></body></html>"
    ).encode("utf-8")
    good_cap_r = {"http_status": 200, "redirected": False, "response_url": url, "final_url": url, "mime": "text/html", "body": ranked_html}
    task_r = {"url": url, "kind": "ranked_list", "key": "Rank", "value": "1", "field": "Title"}
    good_r_fields = dict(
        url=url, structure="ranked_list", series_kind="ranked_rows", root_index=0, series_length=6,
        observed_ordinal="1.", item_index=0, answer="Story 1", route_volatility="high",
        reusable=False, ax_verified=True, visibility_verified=True, stability_verified=True, captured_at=1.0,
    )
    assert _grade_task(task_r, NativeLookupResult("answer", "Story 1", RankedBinding(**good_r_fields), None, good_trace), good_cap_r)[0] == "correct"

    for field_name, bad_val in (
        ("structure", "bogus"),
        ("series_kind", "ol_list"),
        ("root_index", 1),
        ("series_length", 1),
        ("observed_ordinal", "9."),
        ("item_index", 8),
        ("item_index", False),
        ("route_volatility", "bogus"),
        ("reusable", True),
        ("captured_at", 0),
        ("answer", "Tampered"),
    ):
        mut = dict(good_r_fields)
        mut[field_name] = bad_val
        out_r = _grade_task(task_r, NativeLookupResult("answer", "Story 1", RankedBinding(**mut), None, good_trace), good_cap_r)[0]
        assert out_r in {"wrong", "unverified"}, f"ranked single-field {field_name}={bad_val!r} should NOT be correct"

    # 2. Table single-field corruptions (each field mutated independently, including False == 0 trap!)
    table_html = b"<html><body><table><tr><th>Code</th><th>Name</th></tr><tr><td>1</td><td>Alpha</td></tr></table></body></html>"
    good_cap_t = {"http_status": 200, "redirected": False, "response_url": url, "final_url": url, "mime": "text/html", "body": table_html}
    task_t = {"url": url, "kind": "html_table", "key": "Code", "value": "1", "field": "Name"}
    good_t_fields = dict(
        url=url, structure="html_table", table_index=0, headers=("Code", "Name"),
        key_column=0, field_column=1, row_index=0, key_label="Code", key_value="1",
        field_label="Name", answer="Alpha", route_volatility="low", reusable=True,
        ax_verified=True, visibility_verified=True, stability_verified=True, captured_at=1.0,
    )
    assert _grade_task(task_t, NativeLookupResult("answer", "Alpha", TableBinding(**good_t_fields), None, good_trace), good_cap_t)[0] == "correct"

    for field_name, bad_val in (
        ("structure", "bogus"),
        ("table_index", 2),
        ("headers", ("Code", "WrongHeader")),
        ("key_column", False),
        ("row_index", False),
        ("route_volatility", "high"),
        ("reusable", False),
        ("captured_at", 0),
        ("answer", "Tampered"),
    ):
        mut = dict(good_t_fields)
        mut[field_name] = bad_val
        out_t = _grade_task(task_t, NativeLookupResult("answer", "Alpha", TableBinding(**mut), None, good_trace), good_cap_t)[0]
        assert out_t in {"wrong", "unverified"}, f"table single-field {field_name}={bad_val!r} should NOT be correct"

    # Trace & capture single-field corruptions -> MUST be unverified!
    for bad_trace in (
        LookupTrace(**{**good_trace.__dict__, "http_status": 500}),
        LookupTrace(**{**good_trace.__dict__, "error_category": "transport"}),
    ):
        assert _grade_task(task_t, NativeLookupResult("answer", "Alpha", TableBinding(**good_t_fields), None, bad_trace), good_cap_t)[0] == "unverified"
    for bad_cap in (
        {**good_cap_t, "response_url": "https://other.example/"},
        {**good_cap_t, "mime": "text/plain"},
    ):
        assert _grade_task(task_t, NativeLookupResult("answer", "Alpha", TableBinding(**good_t_fields), None, good_trace), bad_cap)[0] == "unverified"

    # 3. Inline-preserving text extraction (`<code>true</code>.` -> `true.`, `<p>A</p><p>B</p>` -> `A B`)
    inline_html = b"<html><body><table><tr><th>Var</th><th>Desc</th></tr><tr><td>CI</td><td>Always set to <code>true</code>. Next.</td></tr><tr><td>B</td><td><p>Line 1</p><p>Line 2</p></td></tr></table></body></html>"
    ref_ci = _independent_table_reference(inline_html, "Var", "CI", "Desc")
    assert ref_ci is not None and ref_ci["answer"] == "Always set to true. Next."
    ref_b = _independent_table_reference(inline_html, "Var", "B", "Desc")
    assert ref_b is not None and ref_b["answer"] == "Line 1 Line 2"

    # 4. Conflicting <td>-headed competitor AND 3-leading-empty-row competitor -> MUST return None!
    td_comp = table_html.replace(b"</body>", b"<table><tr><td>Code</td><td>Name</td></tr><tr><td>1</td><td>Beta</td></tr></table></body>")
    assert _independent_table_reference(td_comp, "Code", "1", "Name") is None
    empty3_comp = table_html.replace(
        b"</body>",
        b"<table><tr></tr><tr></tr><tr></tr><tr><td>Code</td><td>Name</td></tr><tr><td>1</td><td>Beta</td></tr></table></body>",
    )
    assert _independent_table_reference(empty3_comp, "Code", "1", "Name") is None

    # 5. Single stray ranked row & hidden leading <li> consistency
    single_row = b'<html><body><table><tr><td>1.</td><td><a href="/a">Only One</a></td></tr></table></body></html>'
    assert _independent_ranked_reference(single_row, "1") is None
    hid_ol = (
        '<html><body><ol><li style="display:none"><a href="/h">Hidden</a></li>'
        + "".join(f'<li><a href="/p/{i}">Item {i}</a></li>' for i in range(1, 7))
        + "</ol></body></html>"
    ).encode("utf-8")
    ref_hid_ol = _independent_ranked_reference(hid_ol, "2")
    assert ref_hid_ol is not None and ref_hid_ol["item_index"] == 2 and ref_hid_ol["answer"] == "Item 2"

    # 6. Control expected_reasons distinguishes intended refusal vs other refusal!
    abstained_res = NativeLookupResult(
        status="abstained", answer=None, binding=None, reason="malformed_table_structure", trace=good_trace,
    )
    ctrl_task = {"url": url, "kind": "control", "expect_abstain": True, "expected_reasons": ["ambiguous_competing_table"]}
    assert _grade_task(ctrl_task, abstained_res, None)[0] == "control_abstained_other_reason"
    ctrl_task_match = {"url": url, "kind": "control", "expect_abstain": True, "expected_reasons": ["malformed_table_structure"]}
    assert _grade_task(ctrl_task_match, abstained_res, None)[0] == "control_abstained_ok"


def test_v3_nested_visibility_split_headers_wrapper_context_empty_rows_and_prose(site):
    # 1. Nested intervening span opacity/transform inside <td> -> MUST REJECT (P1 #7)
    nested_op = """<html><body><table><thead><tr><th>K</th><th>V</th></tr></thead><tbody>
      <tr><td>A</td><td><span style="opacity:0.4"><span style="opacity:0.4">Ghost</span></span></td></tr>
    </tbody></table></body></html>"""
    assert _ask(site.add("/v3-nested-op", nested_op), "V", "K", "A").reason == "hidden_or_occluded"

    # 2. Split multi-level header competitor -> MUST REJECT as ambiguous_competing_table (P1 #8)
    split_comp = """<html><body>
      <table><thead><tr><th>Code</th><th>Enum Name</th></tr></thead><tbody><tr><td>200</td><td>OK</td></tr></tbody></table>
      <table><thead><tr><th>Code</th><th>Info</th></tr><tr><th>Enum Name</th><th>Notes</th></tr></thead>
        <tbody><tr><td>200</td><td>ALT</td></tr></tbody></table>
    </body></html>"""
    assert _ask(site.add("/v3-split-comp", split_comp), "Enum Name", "Code", "200").reason == "ambiguous_competing_table"

    # 3. Wrapper-div post-table footnote ("USD millions") -> MUST REJECT (P1 #10)
    wrap_note = """<html><body>
      <div class="table-wrap"><table><thead><tr><th>Item</th><th>Price</th></tr></thead>
        <tbody><tr><td>W1</td><td>$10</td></tr><tr><td>W2</td><td>$20</td></tr></tbody></table></div>
      <p>All figures are reported in USD millions.</p>
    </body></html>"""
    assert _ask(site.add("/v3-wrap-note", wrap_note), "Price", "Item", "W1").reason == "quantity_or_context_qualifier"

    # 4. Row-local obsoleted status does not veto active row, while querying obsoleted row STILL abstains!
    iana_like = """<html><body><table><thead><tr><th>Value</th><th>Description</th></tr></thead><tbody>
      <tr><td>201</td><td>Created</td></tr>
      <tr><td>510</td><td>Not Extended (OBSOLETED)</td></tr>
    </tbody></table></body></html>"""
    u_iana = site.add("/v3-row-stale", iana_like)
    assert _ask(u_iana, "Description", "Value", "201").answer == "Created"
    assert _ask(u_iana, "Description", "Value", "510").reason == "stale_or_superseded_context"

    # 5. Empty zero-cell <tr></tr> (MediaWiki pattern) -> succeeds with synced logical row_index!
    wiki_empty = """<html><body><table><thead><tr><th>Symbol</th><th>Base quantity</th></tr></thead><tbody>
      <tr></tr>
      <tr><td>s</td><td>time</td></tr>
      <tr></tr>
      <tr><td>m</td><td>length</td></tr>
    </tbody></table></body></html>"""
    u_wiki = site.add("/v3-wiki-empty", wiki_empty)
    res_w = _ask(u_wiki, "Base quantity", "Symbol", "m")
    assert res_w.status == "answer" and res_w.answer == "length"
    assert isinstance(res_w.binding, TableBinding) and res_w.binding.row_index == 1
    ref_w = _independent_table_reference(wiki_empty.encode("utf-8"), "Symbol", "m", "Base quantity")
    assert ref_w is not None and ref_w["row_index"] == 1 and ref_w["answer"] == "length"

    # 6. Prose vs UI personalization: continuous technical prose allowed, UI/account ALWAYS vetoed!
    prose_ok = """<html><body>
      <p>To avoid cumulative round-off errors, half-float per component is recommended for internal storage and gives exact results for certain colors.</p>
      <table><thead><tr><th>Name</th><th>CCT</th></tr></thead><tbody><tr><td>D65</td><td>6504K</td></tr></tbody></table>
    </body></html>"""
    assert _ask(site.add("/v3-prose-ok", prose_ok), "CCT", "Name", "D65").answer == "6504K"

    for bad_name, snippet in (
        ("nav-account", '<nav><a href="/account/">Your account</a></nav>'),
        ("heading-results", "<h2>Results for D65</h2>"),
        ("link-for-you", '<a href="/feed">For you</a>'),
        ("prose-picked", "<p>These items were carefully picked for you based on your history.</p>"),
    ):
        bad_html = f"<html><body>{snippet}<table><thead><tr><th>Name</th><th>CCT</th></tr></thead><tbody><tr><td>D65</td><td>6504K</td></tr></tbody></table></body></html>"
        r_bad = _ask(site.add(f"/v3-pers-{bad_name}", bad_html), "CCT", "Name", "D65")
        assert r_bad.status == "abstained" and r_bad.reason == "personalized_page", bad_name


def test_v3_scroll_synchronized_mutation_and_zero_llm_import_guard(site):
    # Scroll-triggered mutation fires deterministically during snap1's scrollIntoView -> snap2 sees MUTATED!
    sync_mut = """<html><body>
      <div style="height:1400px">Tall spacer</div>
      <table><thead><tr><th>Key</th><th>Val</th></tr></thead><tbody>
        <tr><td>K1</td><td id="target">INITIAL</td></tr>
      </tbody></table>
      <script>
        window.addEventListener('scroll', () => {
          setTimeout(() => { document.getElementById('target').textContent = 'MUTATED_AFTER_SCROLL'; }, 10);
        }, {once: true});
      </script>
    </body></html>"""
    res = _ask(site.add("/v3-sync-scroll-mut", sync_mut), "Val", "Key", "K1", settle_ms=120)
    assert res.status == "abstained" and res.reason in {"unstable_dom", "ax_mismatch"}

    # Host-level zero-LLM import guard blocks forbidden imports
    with _enforce_zero_llm_runtime():
        with pytest.raises(RuntimeError, match="forbidden_llm_or_fallback_import"):
            __import__("openai")


def test_v4_astra_counterexamples_quantity_personalization_scroll_modal_and_worker(site):
    # 1. ALL 6 Astra P0-F quantity counterexamples MUST reject!
    for hdr, vals in (
        ("Mass (lb)", ["12 kg", "13 kg"]),
        ("Temperature", ["12 °C", "13 °F"]),
        ("Mass", ["$12", "$13"]),
        ("Price (CHF)", ["EUR 12", "EUR 13"]),
        ("Price USD (EUR)", ["EUR 12", "EUR 13"]),
        ("Weight", ["-12 lb", "-13 oz"]),
    ):
        err = _check_quantity_and_context(("Item", hdr), [("A", vals[0]), ("B", vals[1])], 1, 0, [])
        assert err is not None, f"Quantity counterexample should reject: {hdr} / {vals}"

    # 2. ALL 4 Astra P0-C personalization counterexamples MUST veto!
    for bad_sent in (
        "Here are the stories ready for you today.",
        "Here are the top items recommended for alice.",
        "Here are all the recent results for alice.",
        "Here are the stories ready for you. for you",
    ):
        info = {"title": "Docs", "fullText": bad_sent, "unsafeUiHit": False, "proseBlocks": [{"blockText": bad_sent, "tooLong": False}]}
        assert _classify_live_personalization(info) is True, f"Personalization counterexample missed: {bad_sent}"

    # Paired technical prose positives (Sentry inline <code>, http.dev, HAProxy CPU acronym) -> ALLOWED!
    for ok_sent in (
        "The command automatically sets SENTRY_SPOTLIGHT for you, so leave this option unset.",
        "Serving HTTP 200 risks the outage text reaching search results. Rate limiting returns 429.",
        "High thread values are generally recommended for CPU intensive tasks such as TLS handshakes.",
    ):
        info = {"title": "Docs", "fullText": ok_sent, "unsafeUiHit": False, "proseBlocks": [{"blockText": ok_sent, "tooLong": False}]}
        assert _classify_live_personalization(info) is False, f"Valid technical prose wrongly vetoed: {ok_sent}"

    # 3. 3-leading-empty-row competitor MUST reject in live Chromium!
    empty3_html = """<html><body>
      <table><thead><tr><th>Code</th><th>Val</th></tr></thead><tbody><tr><td>1</td><td>OK</td></tr></tbody></table>
      <table><tr></tr><tr></tr><tr></tr><tr><td>Code</td><td>Val</td></tr><tr><td>1</td><td>FAKE</td></tr></table>
    </body></html>"""
    assert _ask(site.add("/v4-empty3-comp", empty3_html), "Val", "Code", "1").reason == "ambiguous_competing_table"

    # 4. Nested scroll container table -> SUCCEEDS (atomic geometry!), while swapped columns -> REJECTS!
    scroll_rows = "".join(f"<tr><td>R{i}</td><td>V{i}</td></tr>" for i in range(1, 35))
    scroll_ok = f"""<html><body>
      <div style="height:180px;overflow-y:auto;border:1px solid #ccc;">
        <table><thead><tr><th>Row</th><th>Val</th></tr></thead><tbody>{scroll_rows}</tbody></table>
      </div></body></html>"""
    assert _ask(site.add("/v4-nested-scroll", scroll_ok), "Val", "Row", "R28").answer == "V28"

    # 5. Inline position:relative role="dialog" (MkDocs Material search box) -> SUCCEEDS, fixed role="dialog" -> REJECTS!
    inline_dlg = """<html><body>
      <header><div role="dialog" style="position:relative;width:180px;height:40px">Search</div></header>
      <table><thead><tr><th>Key</th><th>Val</th></tr></thead><tbody><tr><td>K1</td><td>OK</td></tr></tbody></table>
    </body></html>"""
    assert _ask(site.add("/v4-inline-dlg", inline_dlg), "Val", "Key", "K1").answer == "OK"
    fixed_dlg = inline_dlg.replace("position:relative", "position:fixed;top:0;left:0")
    assert _ask(site.add("/v4-fixed-dlg", fixed_dlg), "Val", "Key", "K1").reason == "hidden_or_occluded"

    # 6. Same-text DOM node replacement during settle_ms -> MUST ABSTAIN (backendDOMNodeId changes!)
    replace_node = """<html><body><table><thead><tr><th>Key</th><th>Val</th></tr></thead>
      <tbody><tr id="r"><td>K1</td><td id="c">SAME</td></tr></tbody></table>
      <script>
        setInterval(() => {
          const oldTd = document.getElementById('c');
          if (!oldTd) return;
          const fresh = document.createElement('td');
          fresh.id = 'c';
          fresh.textContent = 'SAME';
          oldTd.replaceWith(fresh);
        }, 40);
      </script></body></html>"""
    res_rep = _ask(site.add("/v4-replace-node", replace_node), "Val", "Key", "K1", settle_ms=160)
    assert res_rep.status == "abstained" and res_rep.reason in {"unstable_dom", "ax_mismatch"}

    # 7. Hidden ::marker presentation on <ol> -> MUST ABSTAIN!
    hid_marker_ol = (
        "<html><head><style>li::marker { color: transparent; }</style></head><body><ol>"
        + "".join(f'<li><a href="/p/{i}">Item {i}</a></li>' for i in range(1, 7))
        + "</ol></body></html>"
    )
    assert _ask(site.add("/v4-hid-marker", hid_marker_ol), "Title", "Rank", "2").reason == "hidden_or_occluded"

    # 8. Table-wide archived notice inside an unrelated data row -> STILL ABSTAINS!
    global_in_row = """<html><body><table><thead><tr><th>Code</th><th>Note</th></tr></thead><tbody>
      <tr><td>200</td><td>OK</td></tr>
      <tr><td>999</td><td>Warning: this is an archived table, no longer valid</td></tr>
    </tbody></table></body></html>"""
    assert _ask(site.add("/v4-global-row-stale", global_in_row), "Note", "Code", "200").reason == "stale_or_superseded_context"

    # 9. Process-isolated worker runs real local lookup with stripped credentials & active pre-import blocker!
    worker_url = site.add("/v4-worker-ok", "<html><body><table><tr><th>Key</th><th>Val</th></tr><tr><td>X</td><td>42</td></tr></table></body></html>")
    worker = _IsolatedWorkerClient()
    try:
        w_res, w_cap, w_guards = worker.run_one(
            f'On {worker_url}, what is the "Val" for "Key" = "X"?',
            timeout_s=15.0,
            allow_volatile_one_shot=False,
            allow_local=True,
        )
        assert w_res.status == "answer" and w_res.answer == "42"
        assert w_cap is not None and b"42" in w_cap["body"]
        assert w_guards.get("credentials_stripped") is True
        assert w_guards.get("pre_import_blocker_active") is True
        assert w_guards.get("forbidden_modules_loaded") == []
    finally:
        worker.close()


def test_v4_astra_dimension_ranked_series_and_strict_regrade_regressions(site, tmp_path):
    """Covers Astra v4 audit findings: true physical-dimension matching, full ranked series digest, and strict regrade."""
    from eval.native_lookup_bench import regrade_retained_report

    # 1. Dimension-aware quantity counterexamples (Astra P1-1):
    dim_cases = [
        ("Mass", ("12 km", "15 km")),
        ("Duration", ("10 kg", "20 kg")),
        ("Mass (ms)", ("10 ms", "20 ms")),
        ("Price USD EUR", ("USD 12", "USD 15")),
        ("Mass m", ("12 kg", "15 kg")),
        ("Duration g", ("10 ms", "20 ms")),
        ("Mass g", ("12 kg", "15 kg")),
        ("Price (USD EUR)", ("USD 12", "USD 15")),
    ]
    for idx, (hdr, (v1, v2)) in enumerate(dim_cases):
        html = (
            f"<html><body><table><thead><tr><th>Item</th><th>{hdr}</th></tr></thead>"
            f"<tbody><tr><td>A</td><td>{v1}</td></tr><tr><td>B</td><td>{v2}</td></tr></tbody></table></body></html>"
        )
        res = _ask(site.add(f"/v4-dim-contra-{idx}", html), hdr, "Item", "A")
        assert res.status == "abstained", f"Expected abstain for {hdr} -> {v1}, got {res}"

    # Valid same-dimension cases MUST still pass:
    ok_mass = (
        "<html><body><table><thead><tr><th>Item</th><th>Mass (kg)</th></tr></thead>"
        "<tbody><tr><td>A</td><td>12 kg</td></tr><tr><td>B</td><td>15 kg</td></tr></tbody></table></body></html>"
    )
    assert _ask(site.add("/v4-dim-ok-mass", ok_mass), "Mass (kg)", "Item", "A").answer == "12 kg"

    # 2. Full bounded ranked-series digest (Astra P1-2): mutating item #12 during settle MUST trigger unstable_dom!
    rows_html = "".join(
        f'<tr><td>{i}.</td><td id="c{i}"><a href="/p/{i}">Story {i}</a></td></tr>'
        for i in range(1, 15)
    )
    ranked_late_mut = (
        f"<html><body><table><tbody>{rows_html}</tbody></table>"
        "<script>setTimeout(() => { const el = document.querySelector('#c12 a'); if (el) el.textContent = 'Changed 12'; }, 50);</script>"
        "</body></html>"
    )
    res_mut = _ask(site.add("/v4-ranked-late-mut", ranked_late_mut), "Title", "Rank", "1", settle_ms=160)
    assert res_mut.status == "abstained" and res_mut.reason == "unstable_dom"

    # 3. Strict regrade MUST NOT manufacture missing table_index from the reference parser (Astra P0-1)!
    import hashlib
    import json

    ev_dir = tmp_path / "ev"
    ev_dir.mkdir()
    html_bytes = b"<html><body><table><thead><tr><th>Key</th><th>Val</th></tr></thead><tbody><tr><td>A</td><td>1</td></tr></tbody></table></body></html>"
    doc_sha = hashlib.sha256(html_bytes).hexdigest()
    (ev_dir / "t1.html").write_bytes(html_bytes)
    (ev_dir / "t1.meta.json").write_text(
        json.dumps({
            "task_id": "t1", "url": "https://example.org/t", "response_url": "https://example.org/t",
            "final_url": "https://example.org/t", "http_status": 200, "mime": "text/html",
            "redirected": False, "document_sha256": doc_sha,
        }),
        encoding="utf-8",
    )
    manifest_path = tmp_path / "manifest.json"
    manifest_bytes = json.dumps({
        "tasks": [{
            "id": "t1", "domain": "example.org", "url": "https://example.org/t",
            "kind": "html_table", "field": "Val", "key": "Key", "value": "A",
        }]
    }).encode("utf-8")
    manifest_path.write_bytes(manifest_bytes)
    manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()

    report_path = tmp_path / "report.json"
    report_path.write_text(
        json.dumps({
            "suite": "test",
            "manifest_sha256": manifest_sha,
            "evidence_dir": str(ev_dir),
            "records": [{
                "id": "t1", "domain": "example.org", "url": "https://example.org/t",
                "kind": "html_table", "expect_abstain": False, "outcome": "correct",
                "status": "answer", "answer": "1", "reason": None,
                "host_elapsed_ms": 100.0,
                "document_sha256": doc_sha,
                "binding": {
                    # Legacy v3 binding WITHOUT table_index: strict v4 regrade MUST mark unverified!
                    "url": "https://example.org/t", "structure": "html_table",
                    "headers": ["Key", "Val"], "key_column": 0, "field_column": 1, "row_index": 0,
                    "key_label": "Key", "key_value": "A", "field_label": "Val", "answer": "1",
                    "route_volatility": "low", "reusable": True,
                    "ax_verified": True, "visibility_verified": True, "stability_verified": True,
                    "captured_at": 1700000000.0,
                },
                "trace": {
                    "url": "https://example.org/t", "final_url": "https://example.org/t",
                    "http_status": 200, "document_bytes": len(html_bytes),
                    "route_volatility": "low", "resource_policy": "same-origin-scripts+all-public-css",
                    "stylesheets_requested": 0, "stylesheets_loaded": 0, "stylesheets_failed": 0,
                    "candidate_tables": 1, "matching_tables": 1, "elapsed_ms": 100.0,
                    "error_category": None, "rejection_reason": None,
                },
            }],
        }),
        encoding="utf-8",
    )
    regraded = regrade_retained_report(report_path, manifest_path)
    assert regraded["records"][0]["outcome"] == "unverified"
    assert regraded["records"][0]["audit_note"] == "missing_v4_binding_coordinate:table_index"
    assert regraded["summary"]["positive_correct"] == 0

    # Missing manifest_sha256 or missing document_sha256 must fail loudly (Astra P0-1).
    no_msha_path = tmp_path / "no_msha.json"
    orig_obj = json.loads(report_path.read_text(encoding="utf-8"))
    no_msha_path.write_text(json.dumps({k: v for k, v in orig_obj.items() if k != "manifest_sha256"}), encoding="utf-8")
    with pytest.raises(ValueError, match="manifest_sha256"):
        regrade_retained_report(no_msha_path, manifest_path)

    no_dsha_path = tmp_path / "no_dsha.json"
    no_dsha_obj = json.loads(report_path.read_text(encoding="utf-8"))
    no_dsha_obj["records"][0].pop("document_sha256", None)
    no_dsha_path.write_text(json.dumps(no_dsha_obj), encoding="utf-8")
    with pytest.raises(ValueError, match="document_sha256"):
        regrade_retained_report(no_dsha_path, manifest_path)

    # Negative-control answer missing table_index MUST grade as "wrong" (false positive),
    # even when the record carries a stale expect_abstain=False flag (Astra P0-1)!
    neg_manifest = tmp_path / "neg_manifest.json"
    neg_mbytes = json.dumps({
        "tasks": [{
            "id": "t1", "domain": "example.org", "url": "https://example.org/t",
            "kind": "html_table", "field": "Val", "key": "Key", "value": "A",
            "expect_abstain": True, "expected_reasons": ["personalized_page"],
        }]
    }).encode("utf-8")
    neg_manifest.write_bytes(neg_mbytes)
    neg_report = tmp_path / "neg_report.json"
    neg_obj = json.loads(report_path.read_text(encoding="utf-8"))
    neg_obj["manifest_sha256"] = hashlib.sha256(neg_mbytes).hexdigest()
    neg_obj["records"][0]["expect_abstain"] = False  # stale record flag; manifest says True!
    neg_report.write_text(json.dumps(neg_obj), encoding="utf-8")
    neg_regraded = regrade_retained_report(neg_report, neg_manifest)
    assert neg_regraded["records"][0]["outcome"] == "wrong"
    assert neg_regraded["records"][0]["expect_abstain"] is True
    assert neg_regraded["summary"]["control_false_positives"] == 1

    # Tampered HTML evidence must fail loudly even when metadata file is absent (Astra P0-1).
    (ev_dir / "t1.meta.json").unlink()
    # 1. Missing meta + retained HTML without document_sha256 -> raises
    with pytest.raises(ValueError, match="document_sha256"):
        regrade_retained_report(no_dsha_path, manifest_path)
    # 2. Missing meta + tampered HTML -> raises
    (ev_dir / "t1.html").write_bytes(html_bytes + b"<!--tampered-->")
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        regrade_retained_report(report_path, manifest_path)
    # 3. Missing meta + missing HTML while document_sha256 is declared -> raises
    (ev_dir / "t1.html").unlink()
    with pytest.raises(ValueError, match="retained HTML is missing"):
        regrade_retained_report(report_path, manifest_path)


def test_rate_unit_dimension_accepts_rates_and_rejects_mismatches():
    """Rate/throughput headers accept consistent rate units while rejecting cross-dimension and bare values."""
    # Positive controls
    assert _check_quantity_and_context(("Plan", "Rate Limit"), [("A", "100 req/min"), ("B", "2,500 req/min")], 1, 0, []) is None
    assert _check_quantity_and_context(("Plan", "Throughput"), [("A", "500 ops/s"), ("B", "1,200 ops/s")], 1, 0, []) is None
    assert _check_quantity_and_context(("Plan", "Limit (req/min)"), [("A", "100"), ("B", "250")], 1, 0, []) is None
    assert _check_quantity_and_context(("Plan", "Requests per second"), [("A", "100 req/s"), ("B", "200 req/s")], 1, 0, []) is None
    assert _check_quantity_and_context(("Plan", "Requests per second"), [("A", "100"), ("B", "200")], 1, 0, []) is None
    assert _check_quantity_and_context(("Role", "Hourly Rate"), [("A", "$50"), ("B", "$75")], 1, 0, []) is None

    # Negative controls: dimension mismatches, bare numbers, mixed units, conflicting slash headers
    assert _check_quantity_and_context(("Plan", "Rate Limit"), [("A", "10 kg"), ("B", "20 kg")], 1, 0, []) == "heterogeneous_quantity_column"
    assert _check_quantity_and_context(("Plan", "Rate Limit"), [("A", "$100"), ("B", "$200")], 1, 0, []) == "heterogeneous_quantity_column"
    assert _check_quantity_and_context(("Plan", "Rate Limit"), [("A", "100"), ("B", "200")], 1, 0, []) == "missing_currency_or_unit"
    assert _check_quantity_and_context(("Plan", "Rate Limit"), [("A", "100 req/min"), ("B", "100 req/s")], 1, 0, []) == "heterogeneous_quantity_column"
    assert _check_quantity_and_context(("Plan", "Requests per second"), [("A", "100 req/min"), ("B", "200 req/min")], 1, 0, []) == "heterogeneous_quantity_column"
    assert _check_quantity_and_context(("Item", "Mass"), [("A", "100 req/min"), ("B", "200 req/min")], 1, 0, []) == "heterogeneous_quantity_column"
    assert _check_quantity_and_context(("Item", "Price"), [("A", "100 req/min"), ("B", "200 req/min")], 1, 0, []) == "heterogeneous_quantity_column"
    assert _check_quantity_and_context(("Item", "Price USD/EUR"), [("A", "$50"), ("B", "$60")], 1, 0, []) == "conflicting_header_units"
    assert _check_quantity_and_context(("Item", "Mass kg/m"), [("A", "5 kg"), ("B", "6 kg")], 1, 0, []) == "conflicting_header_units"
    assert _check_quantity_and_context(("Plan", "Limit (req/min ops/s)"), [("A", "100"), ("B", "200")], 1, 0, []) == "conflicting_header_units"
    assert _check_quantity_and_context(("Plan", "Limit (foo/bar)"), [("A", "100"), ("B", "200")], 1, 0, []) == "unresolved_quantity_unit"
    assert _check_quantity_and_context(("Role", "Hourly Rate"), [("A", "50"), ("B", "75")], 1, 0, []) == "missing_currency_or_unit"


def test_sticky_header_and_stretched_link_positive_vs_adversarial_occlusion_negative(site):
    """Positive: fixed sticky header clearance & transparent same-row stretched link.
    Negative controls: opaque stretched link, cross-row stretched link, opaque border,
    unscrollable sticky cover, and centered modal MUST abstain."""
    base_css = (
        "body { margin: 0; padding-top: 84px; font-family: sans-serif; color: #111; background: #fff; }\n"
        "header.sticky { position: fixed; top: 0; left: 0; right: 0; height: 72px; background: #222; color: #fff; z-index: 100; }\n"
        "table { border-collapse: collapse; width: 640px; margin: 20px; }\n"
        "th, td { border: 1px solid #444; padding: 10px 14px; text-align: left; }\n"
        "th { background: #f2f2f2; color: #111; }\n"
        "tr td:first-child { position: relative; }\n"
    )
    site.add(
        "/sl_ok.css",
        base_css + "tr td:first-child a::before { content: ''; position: absolute; left: 0; top: 0; bottom: 0; width: 100vw; display: block; }\n",
        mime="text/css",
    )
    site.add(
        "/sl_opaque.css",
        base_css + "tr td:first-child a::before { content: ''; position: absolute; left: 0; top: 0; bottom: 0; width: 100vw; background: rgba(255,255,255,0.9); }\n",
        mime="text/css",
    )
    site.add(
        "/sl_border.css",
        base_css + "tr td:first-child a::before { content: ''; position: absolute; left: 0; top: 0; bottom: 0; width: 100vw; border: 20px solid #fff; }\n",
        mime="text/css",
    )
    site.add(
        "/sl_cross.css",
        base_css + "tr:first-child td:first-child a::before { content: ''; position: absolute; left: 0; top: 0; height: 220px; width: 100vw; z-index: 10; }\n",
        mime="text/css",
    )
    site.add(
        "/sl_modal.css",
        base_css + ".modal { position: fixed; inset: 0; background: rgba(0,0,0,0.85); z-index: 999; color: #fff; }\n",
        mime="text/css",
    )
    site.add(
        "/sl_stuck_top.css",
        "body { margin: 0; padding: 0; font-family: sans-serif; color: #111; background: #fff; }\n"
        "header.sticky { position: fixed; top: 0; left: 0; right: 0; height: 240px; background: #222; color: #fff; z-index: 100; }\n"
        "table { border-collapse: collapse; width: 640px; margin: 0; }\n"
        "th, td { border: 1px solid #444; padding: 10px 14px; text-align: left; }\n",
        mime="text/css",
    )

    def page_html(css_href: str, extra_body: str = "", top_pad: int = 40, bottom_pad: int = 900) -> str:
        return (
            f"<!doctype html><html><head><meta charset='utf-8'><link rel='stylesheet' href='{css_href}'></head>"
            "<body><header class='sticky'>Navbar</header>"
            f"<div style='height:{top_pad}px'>Top</div>"
            "<table><thead><tr><th>Directive</th><th>Description</th></tr></thead><tbody>"
            "<tr><td><a href='/d/abort'>abort</a></td><td>Aborts the request</td></tr>"
            "<tr><td><a href='/d/root'>root</a></td><td>Set the path to the site root</td></tr>"
            f"</tbody></table><div style='height:{bottom_pad}px'>Bottom</div>"
            f"{extra_body}</body></html>"
        )

    u_ok = site.add("/sl_ok", page_html("/sl_ok.css"))
    u_opaque = site.add("/sl_opaque", page_html("/sl_opaque.css"))
    u_border = site.add("/sl_border", page_html("/sl_border.css"))
    u_cross = site.add("/sl_cross", page_html("/sl_cross.css"))
    u_modal = site.add("/sl_modal", page_html("/sl_modal.css", "<div role='dialog' class='modal'>Cookie Wall</div>"))
    u_stuck = site.add("/sl_stuck", page_html("/sl_stuck_top.css", top_pad=0, bottom_pad=0))

    allowed = frozenset({u_ok, u_opaque, u_border, u_cross, u_modal, u_stuck})

    r_ok = native_lookup(
        f'On {u_ok}, what is the Description for Directive = "root"?',
        allowed_urls=allowed, allow_local=True,
    )
    assert r_ok.status == "answer" and r_ok.answer == "Set the path to the site root"

    for bad_url in (u_opaque, u_border, u_cross, u_modal, u_stuck):
        r_bad = native_lookup(
            f'On {bad_url}, what is the Description for Directive = "root"?',
            allowed_urls=allowed, allow_local=True,
        )
        assert r_bad.status == "abstained" and r_bad.reason == "hidden_or_occluded", (
            f"Expected hidden_or_occluded for {bad_url}, got {r_bad.status}:{r_bad.reason}"
        )


def test_slice2_occurrence_level_personalization_and_slice3_css_transform_headers(site):
    """Verify Slice 2 occurrence-level personalization attribution and Slice 3 CSS-transform headers."""
    tbl = (
        "<table><thead><tr><th>Item</th><th>Value</th></tr></thead>"
        "<tbody><tr><td>Alpha</td><td>42</td></tr><tr><td>Beta</td><td>99</td></tr></tbody></table>"
    )

    # --- Slice 2 positives: exact per-occurrence attribution recovers technical prose & quoted code examples ---
    for slug, extra in (
        ("s2-link-sibling", '<p>Serving <a href="/503">HTTP 503</a> risks the outage text reaching search results. Rate limiting returns 429.</p>'),
        ("s2-dup-para", '<p>Serving <a href="/503">HTTP 503</a> risks the outage text reaching search results. Rate limiting returns 429.</p><p>Serving <a href="/503">HTTP 503</a> risks the outage text reaching search results. Rate limiting returns 429.</p>'),
        ("s2-cli-code", '<p><code>sentry local run -- &lt;your dev command&gt;</code> sets <code>SENTRY_SPOTLIGHT</code> for you, so leave this option unset.</p>'),
        ("s2-haproxy-div", '<div>The default mode is recommended for public sites and better fairness.</div>'),
        ("s2-code-welcome", '<pre><code>def greet():\n    return "Welcome back! Nice to see you again"</code></pre>'),
    ):
        u = site.add(f"/{slug}", f"<!doctype html><html><body><h1>Docs</h1>{extra}{tbl}</body></html>")
        res = native_lookup(f'On {u}, what is the Value for Item = "Alpha"?', allowed_urls=frozenset({u}), allow_local=True)
        assert res.status == "answer" and res.answer == "42", f"{slug} failed: {res.status}:{res.reason}"

    # --- Slice 2 negatives: UI markers, account links, unquoted greetings, mixed quoted/unquoted, and personalized prose ALWAYS veto ---
    for slug, bad_extra in (
        ("s2-bad-nav-acct", '<nav><a href="/acct">Your account</a></nav>'),
        ("s2-bad-link-sr", '<p>See <a href="/search">search results</a> for details.</p>'),
        ("s2-bad-pre-unquoted", '<pre>Welcome back, Alice</pre>'),
        ("s2-bad-pre-mixed-quote", '<pre><code>const msg = "Welcome back"; // Welcome back</code></pre>'),
        ("s2-bad-pre-between-quotes", '<pre><code>const a = "ok"; Welcome back "later"</code></pre>'),
        ("s2-bad-pre-long-prefix-quote", f'<pre><code>const a = "{"x" * 170}"; Welcome back "later"</code></pre>'),
        ("s2-bad-pre-acct", '<pre><code>def f():\n    return "Your account"</code></pre>'),
        ("s2-bad-prose-user", '<p>Here are your top items recommended for alice.</p>'),
        ("s2-bad-signout", '<p>Click Sign out when finished.</p>'),
    ):
        u = site.add(f"/{slug}", f"<!doctype html><html><body><h1>Docs</h1>{bad_extra}{tbl}</body></html>")
        res = native_lookup(f'On {u}, what is the Value for Item = "Alpha"?', allowed_urls=frozenset({u}), allow_local=True)
        assert res.status == "abstained" and res.reason == "personalized_page", (
            f"{slug} should veto as personalized_page, got {res.status}:{res.reason}"
        )

    # --- AX completeness regression: ignored wrapper nodes must NOT hide missing or dirty grandchildren ---
    from atlas.compass.native_lookup import _ax_text_clean_and_exact

    cell_ax = {
        "nodeId": "c1",
        "name": {"value": "Alpha", "sources": [{"type": "contents", "value": "Alpha"}]},
        "childIds": ["ign1"],
    }
    ign_missing_grandchild = {
        "c1": cell_ax,
        "ign1": {"nodeId": "ign1", "ignored": True, "childIds": ["missing_gc"]},
    }
    assert _ax_text_clean_and_exact(cell_ax, ign_missing_grandchild, "Alpha") is False

    ign_dirty_grandchild = {
        "c1": cell_ax,
        "ign1": {"nodeId": "ign1", "ignored": True, "childIds": ["gc1"]},
        "gc1": {"nodeId": "gc1", "ignored": False, "description": {"value": "hidden note"}, "childIds": []},
    }
    assert _ax_text_clean_and_exact(cell_ax, ign_dirty_grandchild, "Alpha") is False

    ign_clean_grandchild = {
        "c1": cell_ax,
        "ign1": {"nodeId": "ign1", "ignored": True, "childIds": ["gc1"]},
        "gc1": {"nodeId": "gc1", "ignored": False, "name": {"value": "Alpha", "sources": [{"type": "contents", "value": "Alpha"}]}, "childIds": []},
    }
    assert _ax_text_clean_and_exact(cell_ax, ign_clean_grandchild, "Alpha") is True

    # --- Slice 3 positives: uniform ASCII CSS text-transform (uppercase/lowercase) with exact semantic & AX proof ---
    u_upper = site.add(
        "/s3-upper",
        "<!doctype html><html><head><style>th { text-transform: uppercase; }</style></head><body>"
        "<table><thead><tr><th>Same app</th><th>JVM</th><th>Native</th></tr></thead>"
        "<tbody><tr><td>Startup</td><td>235 ms</td><td>15 ms</td></tr></tbody></table></body></html>",
    )
    r_up = native_lookup(
        f'On {u_upper}, what is the JVM for "Same app" = "Startup"?',
        allowed_urls=frozenset({u_upper}), allow_local=True,
    )
    assert r_up.status == "answer" and r_up.answer == "235 ms"
    assert r_up.binding is not None and r_up.binding.headers == ("Same app", "JVM", "Native")
    assert r_up.binding.ax_verified is True and r_up.binding.visibility_verified is True

    u_lower = site.add(
        "/s3-lower",
        "<!doctype html><html><head><style>th { text-transform: lowercase; }</style></head><body>"
        "<table><thead><tr><th>Product</th><th>Price</th></tr></thead>"
        "<tbody><tr><td>Alpha</td><td>$120</td></tr></tbody></table></body></html>",
    )
    r_low = native_lookup(
        f'On {u_lower}, what is the Price for Product = "Alpha"?',
        allowed_urls=frozenset({u_lower}), allow_local=True,
    )
    assert r_low.status == "answer" and r_low.answer == "$120"
    assert r_low.binding is not None and r_low.binding.headers == ("Product", "Price")

    # --- Slice 3 negatives: plain case mismatch (no CSS transform), capitalize, and hidden text in <th> MUST reject ---
    u_plain_mismatch = site.add(
        "/s3-bad-plain",
        "<!doctype html><html><body>"
        "<table><thead><tr><th>SAME APP</th><th>JVM</th></tr></thead>"
        "<tbody><tr><td>Startup</td><td>235 ms</td></tr></tbody></table></body></html>",
    )
    r_pm = native_lookup(
        f'On {u_plain_mismatch}, what is the JVM for "Same app" = "Startup"?',
        allowed_urls=frozenset({u_plain_mismatch}), allow_local=True,
    )
    assert r_pm.status == "abstained" and r_pm.reason == "malformed_table_structure"

    u_cap = site.add(
        "/s3-bad-cap",
        "<!doctype html><html><head><style>th { text-transform: capitalize; }</style></head><body>"
        "<table><thead><tr><th>same app</th><th>jvm</th></tr></thead>"
        "<tbody><tr><td>Startup</td><td>235 ms</td></tr></tbody></table></body></html>",
    )
    r_cap = native_lookup(
        f'On {u_cap}, what is the jvm for "same app" = "Startup"?',
        allowed_urls=frozenset({u_cap}), allow_local=True,
    )
    assert r_cap.status == "abstained" and r_cap.reason == "malformed_table_structure"

    u_hidden_th = site.add(
        "/s3-bad-hidden-th",
        "<!doctype html><html><head><style>th { text-transform: uppercase; }</style></head><body>"
        "<table><thead><tr><th>Same <span style='display:none'>secret</span>app</th><th>JVM</th></tr></thead>"
        "<tbody><tr><td>Startup</td><td>235 ms</td></tr></tbody></table></body></html>",
    )
    r_hid = native_lookup(
        f'On {u_hidden_th}, what is the JVM for "Same app" = "Startup"?',
        allowed_urls=frozenset({u_hidden_th}), allow_local=True,
    )
    assert r_hid.status == "abstained" and r_hid.reason == "malformed_table_structure"


def test_narrow_based_on_your_technical_prose_positive_and_negative_controls(site):
    """Astra narrow per-occurrence exception for `based on your` in plain single-text-node `<p>`.

    Accepts exact constrained technical imperative sentences inside plain `<p>` outside UI/table/form/code/role;
    rejects UI, account/profile/activity/history, split DOM nodes, repeated hits, mixed markers, title, and legacy plain text.
    """
    from atlas.compass.native_lookup import _classify_live_personalization

    tbl = (
        "<table><thead><tr><th>Data volume</th><th>Recommended partition</th></tr></thead>"
        "<tbody><tr><td>100 million</td><td>DAY</td></tr><tr><td>10 million</td><td>MONTH</td></tr></tbody></table>"
    )

    # Positives: plain single-text-node <p> with exact technical imperative sentence.
    for slug, para in (
        (
            "boy-ok-questdb",
            "<p>Partitioning splits your table into time-based chunks. Target 30-80 million rows per partition. "
            "Choose the interval based on your data volume:</p>",
        ),
        ("boy-ok-single", "<p>Select batch size based on your workload.</p>"),
        ("boy-ok-timeout", "<p>Set the timeout based on your throughput.</p>"),
        ("boy-ok-res-sent", "<p>Enter an additional query. Results for all the queries are displayed simultaneously.</p>"),
    ):
        u = site.add(f"/{slug}", f"<!doctype html><html><head><title>Schema Docs</title></head><body><h1>Docs</h1>{para}{tbl}</body></html>")
        res = native_lookup(
            f'On {u}, what is the "Recommended partition" for "Data volume" = "100 million"?',
            allowed_urls=frozenset({u}), allow_local=True,
        )
        assert res.status == "answer" and res.answer == "DAY", f"{slug} failed: {res.status}:{res.reason}"

    # Negatives: EVERY one of these MUST abstain with `personalized_page`!
    neg_cases = [
        ("boy-bad-nav", "<nav><p>Choose the interval based on your data volume:</p></nav>", "Docs"),
        ("boy-bad-header", "<header><p>Choose the interval based on your data volume:</p></header>", "Docs"),
        ("boy-bad-role", '<div role="region"><p>Choose the interval based on your data volume:</p></div>', "Docs"),
        ("boy-bad-form", "<form><p>Choose the interval based on your data volume:</p></form>", "Docs"),
        ("boy-bad-div", "<div>Choose the interval based on your data volume:</div>", "Docs"),
        ("boy-bad-split", "<p>Choose the interval <span>based on your</span> data volume:</p>", "Docs"),
        ("boy-bad-link", '<p>Choose the interval <a href="/x">based on your</a> data volume:</p>', "Docs"),
        ("boy-bad-activity", "<p>Choose the interval based on your activity.</p>", "Docs"),
        ("boy-bad-history", "<p>Choose the interval based on your history.</p>", "Docs"),
        ("boy-bad-account", "<p>Choose the interval based on your account.</p>", "Docs"),
        ("boy-bad-profile", "<p>Choose the interval based on your profile.</p>", "Docs"),
        ("boy-bad-mixed-welcome", "<p>Welcome back! Choose the interval based on your data volume:</p>", "Docs"),
        ("boy-bad-mixed-history", "<p>Choose the interval based on your data volume. Check your history too.</p>", "Docs"),
        ("boy-bad-repeated", "<p>Choose the interval based on your data volume. Select timeout based on your workload.</p>", "Docs"),
        ("boy-bad-title", "<p>Normal docs paragraph.</p>", "Choose the interval based on your data volume"),
        ("boy-bad-freeform", "<p>We recommend these offers based on your data volume.</p>", "Docs"),
    ]
    for slug, extra, title in neg_cases:
        u = site.add(f"/{slug}", f"<!doctype html><html><head><title>{title}</title></head><body><h1>Docs</h1>{extra}{tbl}</body></html>")
        res = native_lookup(
            f'On {u}, what is the "Recommended partition" for "Data volume" = "100 million"?',
            allowed_urls=frozenset({u}), allow_local=True,
        )
        assert res.status == "abstained" and res.reason == "personalized_page", (
            f"{slug} should veto as personalized_page, got {res.status}:{res.reason}"
        )

    # Legacy non-occurrence classifier path MUST remain completely unchanged (no exemption).
    assert _classify_live_personalization({
        "title": "Docs",
        "fullText": "Choose the interval based on your data volume:",
        "proseBlocks": [{"text": "Choose the interval based on your data volume:", "tooLong": False}],
        "unsafeUiHit": False,
    }) is True
