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
    is_personalized_page,
    native_lookup,
    parse_strict_lookup_query,
)
from eval.native_lookup_bench import (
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


def test_independent_grader_rejects_bogus_bindings_and_competitors():
    url = "https://example.org/ref"
    trace = LookupTrace(
        url=url, final_url=url, http_status=200, document_bytes=200, route_volatility="low",
        resource_policy="test", stylesheets_requested=1, stylesheets_loaded=1, stylesheets_failed=0,
        candidate_tables=1, matching_tables=1, elapsed_ms=10.0, error_category=None, rejection_reason=None,
    )

    # 1. Ranked binding lies about kind, ordinal, and item_index while answer string matches -> MUST NOT be correct!
    ranked_html = (
        "<html><body><table>"
        + "".join(f'<tr><td>{i}.</td><td><a href="/s/{i}">Story {i}</a></td></tr>' for i in range(1, 7))
        + "</table></body></html>"
    ).encode("utf-8")
    bogus_ranked = NativeLookupResult(
        status="answer",
        answer="Story 1",
        binding=RankedBinding(
            url=url, structure="ranked_list", series_kind="ol_list", series_length=6,
            observed_ordinal="9.", item_index=8, answer="Story 1", route_volatility="high",
            reusable=False, ax_verified=True, visibility_verified=True, stability_verified=True, captured_at=1.0,
        ),
        reason=None,
        trace=trace,
    )
    cap = {"http_status": 200, "redirected": False, "final_url": url, "body": ranked_html}
    outcome_r, _, _ = _grade_task({"url": url, "kind": "ranked_list", "key": "Rank", "value": "1", "field": "Title"}, bogus_ranked, cap)
    assert outcome_r == "wrong"

    # 2. Table binding lies about headers / binding.answer while outer answer matches -> MUST NOT be correct!
    table_html = b"<html><body><table><tr><th>Code</th><th>Name</th></tr><tr><td>1</td><td>Alpha</td></tr></table></body></html>"
    cap_t = {"http_status": 200, "redirected": False, "final_url": url, "body": table_html}
    task_t = {"url": url, "kind": "html_table", "key": "Code", "value": "1", "field": "Name"}

    bad_hdr_res = NativeLookupResult(
        status="answer",
        answer="Alpha",
        binding=TableBinding(
            url=url, structure="html_table", headers=("Code", "WrongHeader"),
            key_column=0, field_column=1, row_index=0, key_label="Code", key_value="1",
            field_label="Name", answer="Alpha", route_volatility="low", reusable=True,
            ax_verified=True, visibility_verified=True, stability_verified=True, captured_at=1.0,
        ),
        reason=None,
        trace=trace,
    )
    assert _grade_task(task_t, bad_hdr_res, cap_t)[0] == "wrong"

    bad_ans_res = NativeLookupResult(
        status="answer",
        answer="Alpha",
        binding=TableBinding(
            url=url, structure="html_table", headers=("Code", "Name"),
            key_column=0, field_column=1, row_index=0, key_label="Code", key_value="1",
            field_label="Name", answer="Tampered", route_volatility="low", reusable=True,
            ax_verified=True, visibility_verified=True, stability_verified=True, captured_at=1.0,
        ),
        reason=None,
        trace=trace,
    )
    assert _grade_task(task_t, bad_ans_res, cap_t)[0] == "unverified"

    # 3. Conflicting <td>-headed same-schema competitor -> reference parser MUST return None (unverified, NEVER correct!)
    td_comp = table_html.replace(b"</body>", b"<table><tr><td>Code</td><td>Name</td></tr><tr><td>1</td><td>Beta</td></tr></table></body>")
    assert _independent_table_reference(td_comp, "Code", "1", "Name") is None

    # 4. Single stray ranked row is NOT a ranked series -> reference parser MUST return None!
    single_row = b'<html><body><table><tr><td>1.</td><td><a href="/a">Only One</a></td></tr></table></body></html>'
    assert _independent_ranked_reference(single_row, "1") is None
